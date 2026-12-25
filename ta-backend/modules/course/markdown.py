"""给 Agent 的精简大纲视图。

- `render_outline_for_agent`：给 Agent 省 Token。只给编号、标题、摘要，
  Agent 先定位编号，再按编号调工具拉 L3 正文。
"""

from collections import defaultdict
from collections.abc import Iterable

from modules.course.models import Course, KnowledgeNode


def _group(nodes: Iterable[KnowledgeNode]) -> dict[int | None, list[KnowledgeNode]]:
    grouped: dict[int | None, list[KnowledgeNode]] = defaultdict(list)
    for node in nodes:
        grouped[node.parent_id].append(node)
    for bucket in grouped.values():
        bucket.sort(key=lambda item: (item.order_index, item.id or 0))
    return grouped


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
