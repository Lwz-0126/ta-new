/**
 * 把模型输出里的 LaTeX 公式标记转成可读纯文本。
 *
 * 教学场景里模型常用 $...$ / $$...$$ 写公式，但前端只跑了 markdown-it，
 * 没有公式渲染器，原始的 $ 定界符与 \times、\text{} 等命令会直接显示在
 * 对话里，干扰阅读。这里在渲染前做轻量清洗：保留数学含义，去掉标记。
 *
 * 不追求完整的 LaTeX 解析，只覆盖助教答案里常见的写法；未知命令的统一
 * 策略是「去掉反斜杠、保留名字」，最差也能读，不会抛错。
 */

/** 常见 LaTeX 命令 -> Unicode 可读符号。 */
const SYMBOL_MAP: Record<string, string> = {
  // 希腊字母
  alpha: "α", beta: "β", gamma: "γ", delta: "δ", epsilon: "ε",
  theta: "θ", lambda: "λ", mu: "μ", pi: "π", rho: "ρ", sigma: "σ",
  tau: "τ", phi: "φ", chi: "χ", psi: "ψ", omega: "ω",
  Gamma: "Γ", Delta: "Δ", Theta: "Θ", Lambda: "Λ", Xi: "Ξ",
  Pi: "Π", Sigma: "Σ", Phi: "Φ", Psi: "Ψ", Omega: "Ω",
  // 运算符与关系
  times: "×", div: "÷", pm: "±", mp: "∓", cdot: "·", ast: "∗", star: "⋆",
  le: "≤", leq: "≤", ge: "≥", geq: "≥", ne: "≠", neq: "≠", approx: "≈",
  equiv: "≡", propto: "∝", ll: "≪", gg: "≫", in: "∈", notin: "∉",
  subset: "⊂", supset: "⊃", subseteq: "⊆", supseteq: "⊇", cup: "∪", cap: "∩",
  emptyset: "∅", varnothing: "∅", forall: "∀", exists: "∃", nexists: "∄",
  neg: "¬", land: "∧", lor: "∨", therefore: "∴", because: "∵",
  // 函数与记号
  infty: "∞", partial: "∂", nabla: "∇", sqrt: "√", angle: "∠",
  triangle: "△", perp: "⊥", parallel: "∥", degrees: "°",
  ellipsis: "…", dots: "…", cdots: "⋯", vdots: "⋮", ddots: "⋱", ldots: "…",
  // 箭头
  to: "→", rightarrow: "→", leftarrow: "←", leftrightarrow: "↔",
  Rightarrow: "⇒", Leftarrow: "⇐", Leftrightarrow: "⇔", mapsto: "↦",
  uparrow: "↑", downarrow: "↓",
  // 花括号（LaTeX 里 { } 是语法，\{ \} 才是字面量）
  "{": "\u0001", "}": "\u0002", lbrace: "\u0001", rbrace: "\u0002", langle: "⟨", rangle: "⟩",
  // 文本函数：直接去掉，后面的字母/单词保留
  text: "", textbf: "", textit: "", mathrm: "", mathbf: "", mathit: "",
  operatorname: "", displaystyle: "",limits: "",quad: " ",qquad: "  ",
  " ": " ",
};

/** 上标/下标里常见字符的 Unicode 形式。 */
const SUPERSCRIPT: Record<string, string> = {
  "0": "⁰", "1": "¹", "2": "²", "3": "³", "4": "⁴", "5": "⁵",
  "6": "⁶", "7": "⁷", "8": "⁸", "9": "⁹",
  "+": "⁺", "-": "⁻", "=": "⁼", "(": "⁽", ")": "⁾",
  i: "ⁱ", n: "ⁿ", x: "ˣ", T: "ᵀ",
};
const SUBSCRIPT: Record<string, string> = {
  "0": "₀", "1": "₁", "2": "₂", "3": "₃", "4": "₄", "5": "₅",
  "6": "₆", "7": "₇", "8": "₈", "9": "₉",
  "+": "₊", "-": "₋", "=": "₌", "(": "₍", ")": "₎",
  i: "ᵢ", j: "ⱼ", k: "ₖ", n: "ₙ", x: "ₓ", t: "ₜ",
};

function mapChars(text: string, table: Record<string, string>): string {
  return [...text].map((char) => table[char] ?? char).join("");
}

/** 去掉花括号但保留内容：{abc} -> abc；嵌套也按最内层内容处理。 */
function stripBraces(text: string): string {
  let previous: string;
  do {
    previous = text;
    text = text.replace(/\{([^{}]*)\}/g, "$1");
  } while (text !== previous);
  return text;
}

/** 处理 \frac{a}{b} -> (a)/(b)，兼容 \dfrac / \tfrac。 */
function convertFractions(text: string): string {
  let result = text;
  let previous: string;
  do {
    previous = result;
    result = result.replace(
      /\\[dt]?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}/g,
      (_match, numerator: string, denominator: string) =>
        `(${numerator.trim()})/(${denominator.trim()})`,
    );
  } while (result !== previous);
  return result;
}

/** 把 ^{...} / _{...} 转成 Unicode 上下标，单字符 ^2 / _i 也处理。 */
function convertScripts(text: string): string {
  return text
    .replace(/\^\{([^{}]*)\}/g, (_match, body: string) => mapChars(body, SUPERSCRIPT))
    .replace(/_\{([^{}]*)\}/g, (_match, body: string) => mapChars(body, SUBSCRIPT))
    .replace(/\^(\w)/g, (_match, char: string) => SUPERSCRIPT[char] ?? `^${char}`)
    .replace(/_(\w)/g, (_match, char: string) => SUBSCRIPT[char] ?? `_${char}`);
}

/** 清洗一段公式内部文本（不含 $ 定界符）。 */
function cleanFormula(expression: string): string {
  let text = expression.trim();
  text = convertFractions(text);
  // \text{地址} -> 地址；\mathbb{R} -> R 等：命令名单独出现时按映射替换。
  text = text.replace(
    /\\[A-Za-z]+|\\\{|\\\}|\\,/g,
    (command) => {
      const name = command.slice(1);
      if (name in SYMBOL_MAP) return SYMBOL_MAP[name] ?? "";
      // 未知命令：去掉反斜杠保留名字，保证内容可读。
      return name;
    },
  );
  text = stripBraces(text);
  text = convertScripts(text);
  // 还原占位的字面花括号（避免被 stripBraces 当语法括号吃掉）
  text = text.replace(/\u0001/g, "{").replace(/\u0002/g, "}");
  // 行内公式里 \\ 表示换行，压成空格；多余空白合并。
  return text.replace(/\\\\[\s]*/g, " ").replace(/\s+/g, " ").trim();
}

/**
 * 把文本中的 LaTeX 公式标记转成可读文字。
 *
 * - $$...$$（含换行）先处理，按块保留独立段落；
 * - $...$ 行内公式就地替换；
 * - 不成对的单个 $ 原样保留，避免截断的流式内容被误伤。
 */
export function cleanLatex(input: string): string {
  if (!input || (!input.includes("$") && !input.includes("\\"))) {
    return input;
  }

  // 块级公式：$$...$$ 或 \[...\]
  let text = input.replace(/\$\$([\s\S]+?)\$\$/g, (_match, formula: string) => {
    const cleaned = cleanFormula(formula);
    return cleaned ? `\n${cleaned}\n` : "\n";
  });
  text = text.replace(/\\\[([\s\S]+?)\\\]/g, (_match, formula: string) => {
    const cleaned = cleanFormula(formula);
    return cleaned ? `\n${cleaned}\n` : "\n";
  });

  // 行内公式：$...$ 或 \(...\)；要求内容非空且不在换行两端。
  text = text.replace(/\$([^\n$]+)\$/g, (_match, formula: string) => {
    const cleaned = cleanFormula(formula);
    return cleaned || "";
  });
  text = text.replace(/\\\(([^\n]+?)\\\)/g, (_match, formula: string) => {
    return cleanFormula(formula);
  });

  // 公式外的零散 LaTeX 命令（如 \Omega、\times）也一并清洗，
  // 但只处理白名单里的符号命令，避免误伤代码或路径里的反斜杠。
  text = text.replace(
    /\\[A-Za-z]+/g,
    (command) => SYMBOL_MAP[command.slice(1)] ?? command,
  );

  return text;
}
