import type { CourseProgress, PracticeDiagnosis } from "@/types/index.ts";

export interface DiagnosisCandidate {
  course: CourseProgress;
  unitId: string;
  unitTitle: string;
}

/** hint_level 0–3 对应的教学干预强度。 */
export const HINT_LABELS = ["直接推进", "点方向提问", "关键公式/伪代码", "完整推导与反例"];

/** 在当前课程口径下挑待继续单元：优先 in_progress，其次 not_started，最多 limit 条。 */
export function pickDiagnosisCandidates(
  courses: CourseProgress[],
  scope: string,
  limit = 3,
): DiagnosisCandidate[] {
  const scoped = scope === "all" ? courses : courses.filter((item) => item.course_id === scope);
  const items: DiagnosisCandidate[] = [];

  for (const course of scoped) {
    const unit =
      course.units.find((item) => item.status === "in_progress") ??
      course.units.find((item) => item.status === "not_started");
    if (unit) {
      items.push({ course, unitId: unit.unit_id, unitTitle: unit.title });
    }
    if (items.length >= limit) {
      break;
    }
  }

  return items;
}

/** 筛出仍需补强的先修节点（level < 3 或近期作答有错因记录）。 */
export function weakPrerequisiteLabels(item: PracticeDiagnosis): string[] {
  return item.prerequisites
    .filter((prereq) => prereq.level < 3 || prereq.reason !== "已达标")
    .map((prereq) => `${prereq.title}（${prereq.reason}）`);
}
