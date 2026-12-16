import { describe, expect, it } from "vite-plus/test";
import { cleanLatex } from "@/utils/latex.ts";

describe("cleanLatex with real assistant messages", () => {
  it("removes $ and backslash commands from real formulas", () => {
    const samples = [
      "$1 + 1 = 2$",
      String.raw`$$\text{地址}(i) = \text{起始地址} + i \times \text{元素大小}$$`,
      "给定下标 $i$，可以直接算出地址，访问 `a[i]` 是 $O(1)$，这是数组最大的优势。",
      String.raw`通常记作 $\Omega$（或 $S$），样本点记作 $\omega$。$\Omega=\{\omega_1,\omega_2,\dots\}$。`,
      String.raw`掷一颗骰子，$\Omega=\{1,2,3,4,5,6\}$。`,
    ];
    for (const raw of samples) {
      const out = cleanLatex(raw);
      expect(out, `input: ${raw}`).not.toContain("$");
      expect(out, `input: ${raw}`).not.toMatch(/\\[A-Za-z]+/);
    }
  });

  it("keeps readable math symbols", () => {
    expect(cleanLatex(String.raw`$$\text{地址}(i) = \text{起始地址} + i \times \text{元素大小}$$`))
      .toContain("×");
    expect(cleanLatex("记作 $\\Omega$ 和 $\\omega$")).toBe("记作 Ω 和 ω");
  });
});
