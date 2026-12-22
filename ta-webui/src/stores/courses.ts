import { computed, ref } from "vue";
import { defineStore } from "pinia";

import { getCourse, getUnit, listCourses } from "@/api/course.ts";
import type { CourseDetail, CourseSummary, CourseTreeNode, UnitDetail } from "@/types/index.ts";
import { errorMessage } from "@/utils/errors.ts";
import { isLoading, type LoadStatus } from "@/utils/status.ts";

function flattenUnits(tree: CourseTreeNode[]): CourseTreeNode[] {
  return tree.flatMap((node) => (node.kind === "unit" ? [node] : flattenUnits(node.children)));
}

const PAGE_SIZE = 12;

export const useCoursesStore = defineStore("courses", () => {
  const courses = ref<CourseSummary[]>([]);
  const currentCourse = ref<CourseDetail | null>(null);
  const currentUnit = ref<UnitDetail | null>(null);
  const status = ref<LoadStatus>("idle");
  const error = ref<string | null>(null);
  const loading = computed(() => isLoading(status.value));

  // 知识库列表专用：支持搜索 + 分页，与聊天用的课程下拉（courses）互不影响。
  const catalog = ref<CourseSummary[]>([]);
  const catalogQuery = ref("");
  const catalogStatus = ref<LoadStatus>("idle");
  const catalogError = ref<string | null>(null);
  const catalogHasMore = ref(false);
  const catalogLoadingMore = ref(false);
  let catalogSeq = 0;
  const catalogLoading = computed(() => isLoading(catalogStatus.value));

  const units = computed(() => (currentCourse.value ? flattenUnits(currentCourse.value.tree) : []));
  const currentUnitId = computed(() => currentUnit.value?.id ?? null);

  let courseSeq = 0;
  let unitSeq = 0;

  async function loadCourses(force = false): Promise<void> {
    if (!force && courses.value.length > 0) {
      return;
    }

    status.value = "loading";
    error.value = null;

    try {
      courses.value = await listCourses();
      status.value = "ready";
    } catch (cause) {
      error.value = errorMessage(cause);
      status.value = "error";
    }
  }

  async function loadCourse(courseId: string, unitId?: string): Promise<void> {
    const seq = ++courseSeq;
    unitSeq++;
    status.value = "loading";
    error.value = null;

    try {
      const course = await getCourse(courseId);
      if (seq !== courseSeq) {
        return;
      }

      currentCourse.value = course;
      const targetId = unitId ?? flattenUnits(course.tree)[0]?.id;
      const unit = targetId ? await getUnit(courseId, targetId) : null;
      if (seq !== courseSeq) {
        return;
      }

      currentUnit.value = unit;
      status.value = "ready";
    } catch (cause) {
      if (seq !== courseSeq) {
        return;
      }

      currentCourse.value = null;
      currentUnit.value = null;
      error.value = errorMessage(cause);
      status.value = "error";
    }
  }

  async function selectUnit(unitId: string): Promise<void> {
    if (!currentCourse.value) {
      return;
    }

    const seq = ++unitSeq;
    const courseId = currentCourse.value.id;
    status.value = "loading";
    error.value = null;

    try {
      const unit = await getUnit(courseId, unitId);
      if (seq !== unitSeq || currentCourse.value?.id !== courseId) {
        return;
      }

      currentUnit.value = unit;
      status.value = "ready";
    } catch (cause) {
      if (seq !== unitSeq) {
        return;
      }

      error.value = errorMessage(cause);
      status.value = "error";
    }
  }

  async function searchCatalog(reset = true): Promise<void> {
    const seq = ++catalogSeq;
    if (reset) {
      catalogStatus.value = "loading";
      catalogError.value = null;
      catalog.value = [];
    } else {
      catalogLoadingMore.value = true;
    }

    try {
      const offset = reset ? 0 : catalog.value.length;
      const page = await listCourses({
        q: catalogQuery.value,
        offset,
        limit: PAGE_SIZE,
      });
      if (seq !== catalogSeq) {
        return;
      }
      catalog.value = reset ? page : [...catalog.value, ...page];
      catalogHasMore.value = page.length === PAGE_SIZE;
      catalogStatus.value = "ready";
    } catch (cause) {
      if (seq !== catalogSeq) {
        return;
      }
      catalogError.value = errorMessage(cause);
      if (reset) {
        catalogStatus.value = "error";
      }
    } finally {
      if (seq === catalogSeq) {
        catalogLoadingMore.value = false;
      }
    }
  }

  async function loadMoreCatalog(): Promise<void> {
    if (!catalogHasMore.value || catalogLoadingMore.value) {
      return;
    }
    await searchCatalog(false);
  }

  function clear(): void {
    courseSeq++;
    unitSeq++;
    catalogSeq++;
    courses.value = [];
    catalog.value = [];
    catalogQuery.value = "";
    catalogStatus.value = "idle";
    catalogError.value = null;
    catalogHasMore.value = false;
    catalogLoadingMore.value = false;
    currentCourse.value = null;
    currentUnit.value = null;
    status.value = "idle";
    error.value = null;
  }

  return {
    courses,
    currentCourse,
    currentUnit,
    units,
    currentUnitId,
    status,
    loading,
    error,
    catalog,
    catalogQuery,
    catalogStatus,
    catalogError,
    catalogHasMore,
    catalogLoadingMore,
    catalogLoading,
    searchCatalog,
    loadMoreCatalog,
    loadCourses,
    loadCourse,
    selectUnit,
    clear,
  };
});
