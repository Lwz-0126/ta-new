"""渐进式披露的两种文本视图。

- `render_review_markdown`：给人审阅。L1 总览表 + L2 章节 + L3 `<details>` 折叠正文，
  打开文档 5 秒能确认骨架对不对，点开才逐条审阅。
- `render_outline_for_agent`：给 Agent 省 Token。只给编号、标题、摘要，
  Agent 先定位编号，再按编号调工具拉 L3 正文。
"""

from collections import defaultdict
from collections.abc import Iterable

from modules.course.models import Course, KnowledgeNode, ReviewStatus
from modules.course.schemas import ResourceRef


def _group(nodes: Iterable[KnowledgeNode]) -> dict[int | None, list[KnowledgeNode]]:
    grouped: dict[int | None, list[KnowledgeNode]] = defaultdict(list)
    for node in nodes:
        grouped[node.parent_id].append(node)
    for bucket in grouped.values():
        bucket.sort(key=lambda item: (item.order_index, item.id or 0))
    return grouped


def _source_note(refs: list[ResourceRef]) -> str:
    if not refs:
        return ""
    parts = []
    for ref in refs:
        locator = f" {ref.locator}" if ref.locator else ""
        parts.append(f"`{ref.title}`{locator}")
    return " · 来源: " + "、".join(parts)


def _body(node: KnowledgeNode) -> str:
    """节点正文。

    很多正文本身以 `## 标题` 开头，而折叠块的 summary 已经写了标题，
    所以这里去掉第一行重复的 `#` 标题，避免同一个标题出现两次。
    """
    body = (node.content_md or "").strip()
    if not body:
        return "_（待补充详细内容）_"

    first, _, rest = body.partition("\n")
    if first.lstrip("#").strip() == node.title.strip() and rest.strip():
        return rest.strip()
    return body


def render_review_markdown(
    course: Course,
    nodes: list[KnowledgeNode],
    refs_by_node: dict[int, list[ResourceRef]],
    resource_count: int,
) -> str:
    grouped = _group(nodes)
    parent_ids = {node.parent_id for node in nodes if node.parent_id is not None}
    leaves = [node for node in nodes if node.id not in parent_ids]
    approved = sum(
        1 for node in leaves if node.review_status == ReviewStatus.APPROVED.value
    )
    chapters = grouped.get(None, [])

    lines: list[str] = [
        f"# {course.title}",
        "",
        f"> 审阅进度：`{approved}/{len(leaves)}` 已确认 · 关联资料：{resource_count} 份",
        "",
        "## 课程总览（L1）",
        "",
        "| 章节 | 一句话摘要 | 难度 | 审阅状态 |",
        "| --- | --- | :---: | :---: |",
    ]
    for chapter in chapters:
        summary = chapter.summary or "—"
        lines.append(
            f"| {chapter.title} | {summary} | {chapter.difficulty}/5 | "
            f"`{chapter.review_status}` |"
        )

    for index, chapter in enumerate(chapters, start=1):
        lines += ["", "---", "", f"## {index}. {chapter.title}（L2）", ""]
        if chapter.summary:
            lines.append(f"> {chapter.summary}（`{chapter.review_status}`）")

        for leaf in grouped.get(chapter.id, []):
            refs = refs_by_node.get(leaf.id or 0, [])
            lines += [
                "",
                "<details>",
                f"<summary><b>{leaf.title}</b> · 难度 {leaf.difficulty}/5 · "
                f"[{leaf.review_status}]{_source_note(refs)}</summary>",
                "",
            ]
            if leaf.summary:
                lines += [f"- **一句话摘要**：{leaf.summary}", ""]
            lines += [_body(leaf), "</details>"]

    return "\n".join(lines) + "\n"


def render_outline_for_agent(course: Course, nodes: list[KnowledgeNode]) -> str:
    grouped = _group(nodes)
    lines: list[str] = [f"课程：{course.title}"]

    def walk(parent_id: int | None, indent: str) -> None:
        for node in grouped.get(parent_id, []):
            summary = f"：{node.summary}" if node.summary else ""
            lines.append(f"{indent}- [#{node.id}] {node.title}{summary}")
            walk(node.id, indent + "  ")

    walk(None, "")
    return "\n".join(lines) + "\n"
