import { computed, ref } from "vue";
import { defineStore } from "pinia";

import { getMastery, getProgress, listProgress, listRecentActivity } from "@/api/learner.ts";
import type { CourseProgress, MasteryScore, RecentActivity } from "@/types/index.ts";
import { errorMessage } from "@/utils/errors.ts";
import { isLoading, type LoadStatus } from "@/utils/status.ts";

export const useProgressStore = defineStore("progress", () => {
  /** 全部课程的进度，学情诊断页用。 */
  const courses = ref<CourseProgress[]>([]);
  /** 单门课程的进度，知识库详情页用。 */
  const current = ref<CourseProgress | null>(null);
  const mastery = ref<MasteryScore[] | null>(null);
  /** 多维评估口径："all" 为跨课程，其余为具体课程 id；默认跟随最近活动的课程。 */
  const masteryScope = ref<string>("all");
  const recent = ref<RecentActivity[]>([]);

  const status = ref<LoadStatus>("idle");
  const error = ref<string | null>(null);
  const loading = computed(() => isLoading(status.value));

  let courseSeq = 0;
  let scopeChosen = false;

  function latestCourseId(list: CourseProgress[]): string | null {
    return [...list]
      .filter((item) => Boolean(item.last_activity_at))
      .sort((a, b) => (b.last_activity_at ?? "").localeCompare(a.last_activity_at ?? ""))[0]
      ?.course_id ?? null;
  }

  async function loadAll(): Promise<void> {
    status.value = "loading";
    error.value = null;

    try {
      const [courseList, activityList] = await Promise.all([
        listProgress(),
        listRecentActivity(),
      ]);
      courses.value = courseList;
      recent.value = activityList;
      if (!scopeChosen) {
        masteryScope.value = latestCourseId(courseList) ?? "all";
      }
      mastery.value = await getMastery(
        masteryScope.value === "all" ? undefined : masteryScope.value,
      );
      status.value = "ready";
    } catch (cause) {
      error.value = errorMessage(cause, "无法加载学习进度");
      status.value = "error";
    }
  }

  /** 切换多维评估的课程口径，不影响课程进度列表。 */
  async function setMasteryScope(scope: string): Promise<void> {
    scopeChosen = true;
    masteryScope.value = scope;
    try {
      mastery.value = await getMastery(scope === "all" ? undefined : scope);
    } catch (cause) {
      mastery.value = null;
      error.value = errorMessage(cause, "无法加载掌握维度评估");
    }
  }

  /**
   * 单门课程进度。读取失败只表示"拿不到进度"，不当作页面错误：
   * 知识库详情页在没有进度时仍然要正常展示课程内容。
   */
  async function loadCourse(courseId: string): Promise<void> {
    const seq = ++courseSeq;
    current.value = null;

    try {
      const progress = await getProgress(courseId);
      if (seq === courseSeq) {
        current.value = progress;
      }
    } catch {
      if (seq === courseSeq) {
        current.value = null;
      }
    }
  }

  function clear(): void {
    courseSeq++;
    courses.value = [];
    current.value = null;
    mastery.value = null;
    masteryScope.value = "all";
    scopeChosen = false;
    recent.value = [];
    status.value = "idle";
    error.value = null;
  }

  return {
    courses, current, mastery, masteryScope, recent,
    status, error, loading, loadAll, loadCourse, setMasteryScope, clear,
  };
});
