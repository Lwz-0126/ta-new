import { describe, expect, it } from "vite-plus/test";

import type { CourseProgress, PracticeDiagnosis } from "@/types/index.ts";
import { HINT_LABELS, pickDiagnosisCandidates, weakPrerequisiteLabels } from "@/utils/diagnosis.ts";

const unit = (unit_id: string, title: string, status: CourseProgress["units"][number]["status"]) => ({
  unit_id, title, status,
});

const courses: CourseProgress[] = [
  {
    course_id: "1", title: "数据结构", percent: 0, completed_units: 0, total_units: 2,
    units: [unit("2", "数组", "in_progress"), unit("3", "链表", "not_started")],
  },
  {
    course_id: "2", title: "操作系统", percent: 50, completed_units: 1, total_units: 2,
    units: [unit("10", "进程", "completed"), unit("11", "线程", "in_progress")],
  },
  {
    course_id: "3", title: "计算机网络", percent: 100, completed_units: 1, total_units: 1,
    units: [unit("20", "TCP", "completed")],
  },
];

describe("diagnosis helpers", () => {
  it("picks one in-progress (or first not-started) unit per course within scope", () => {
    expect(pickDiagnosisCandidates(courses, "all").map((item) => item.unitId)).toEqual(["2", "11"]);
    expect(pickDiagnosisCandidates(courses, "2").map((item) => item.unitTitle)).toEqual(["线程"]);
    expect(pickDiagnosisCandidates(courses, "all", 1).map((item) => item.unitId)).toEqual(["2"]);
  });

  it("lists only weak prerequisites and exposes hint strength labels", () => {
    const diagnosis: PracticeDiagnosis = {
      node_id: 2,
      title: "数组",
      level: 1,
      level_label: "听过概念",
      evaluations: 2,
      last_verdict: "incorrect",
      error_tags: [{ tag: "概念混淆", count: 1 }],
      last_misconception: "把连续存储误认为链式存储",
      hint_level: 2,
      last_answer_at: null,
      prerequisites: [
        { node_id: 1, title: "线性表", level: 1, reason: "掌握度 1/5" },
        { node_id: 4, title: "集合", level: 4, reason: "已达标" },
      ],
      pending_question: null,
    };
    expect(weakPrerequisiteLabels(diagnosis)).toEqual(["线性表（掌握度 1/5）"]);
    expect(HINT_LABELS[diagnosis.hint_level]).toBe("关键公式/伪代码");
  });
});
