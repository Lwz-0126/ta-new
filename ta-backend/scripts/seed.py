"""把一份课件目录导入成本地演示数据。

用法（**在 ta-backend 目录下**执行，用 `-m` 才能让 core / modules 可导入）：

    uv run python -m scripts.seed --samples
    uv run python -m scripts.seed --dir D:\\课件\\数据结构
    uv run python -m scripts.seed --samples --reset

它做的事：建演示账号 -> 导入资料 -> 建课 -> 建章和单元 -> 写先修 -> 绑资料 ->
标几条「已审阅」-> 把课程设为已发布。

为什么不直接写 SQL：脚本调用的是 `resource.service.create_resource`，
和网页上传走同一条校验、落盘、解析路径。否则会出现「脚本灌的数据能看，
真实上传的数据报错」这种最难排查的不一致。
"""

import argparse
from pathlib import Path

from sqlmodel import Session, select

from core.database import enging, init_db
from core.errors import ServiceError
from modules.auth import service as auth_service
from modules.resource import service as resource_service
from modules.resource.parsers import PARSERS, VIDEO_EXTENSIONS
from modules.course import service as course_service
from modules.course.models import (
    Course,
    CourseResource,
    KnowledgeNode,
    NodeResource,
    ReviewStatus,
)
from modules.course.schemas import CourseCreate, NodeCreate

DEMO_USERNAME = "demo"
DEMO_PASSWORD = "demo123456"
COURSE_TITLE = "数据结构与算法"
COURSE_DESCRIPTION = "从线性结构到树与图，用可运行的例子理解复杂度、结构与取舍。"
SAMPLES_DIRNAME = "samples"

# (章节标题, 章节摘要, [(单元标题, 单元摘要, 正文 Markdown)])
CHAPTERS: list[tuple[str, str, list[tuple[str, str, str]]]] = [
    (
        "第 1 章 线性结构",
        "把数据排成一条线，理解随机访问与顺序访问的取舍。",
        [
            (
                "数组与链表",
                "连续内存与指针跳转的取舍。",
                "## 数组与链表\n\n"
                "数组随机访问是 O(1)，但头部插入要整体挪动；链表插入是 O(1)，但访问要逐个跳。\n\n"
                "| 操作 | 数组 | 链表 |\n| --- | --- | --- |\n"
                "| 随机访问 | O(1) | O(n) |\n| 头部插入 | O(n) | O(1) |\n\n"
                "> 先问自己：读多还是写多？",
            ),
            (
                "栈与队列",
                "后进先出与先进先出的两种出口。",
                "## 栈与队列\n\n"
                "- **栈**：后进先出，典型场景是函数调用、括号匹配、DFS。\n"
                "- **队列**：先进先出，典型场景是 BFS、任务调度。\n\n"
                "两者都能用数组或链表实现，区别在于把哪一端当作出口。",
            ),
        ],
    ),
    (
        "第 2 章 树",
        "从二叉树到平衡树，理解高度决定了操作代价。",
        [
            (
                "二叉树基础",
                "三种遍历的区别只在访问根的顺序。",
                "## 二叉树基础\n\n"
                "每个节点最多两个孩子。三种深度优先遍历：\n\n"
                "1. 前序：根 → 左 → 右\n2. 中序：左 → 根 → 右\n3. 后序：左 → 右 → 根\n\n"
                "中序遍历在二叉搜索树上会得到有序序列。",
            ),
            (
                "二叉搜索树",
                "左小右大，删除分三种情况。",
                "## 二叉搜索树\n\n"
                "**定义**：对任意节点，左子树所有键都小于它，右子树所有键都大于它。\n\n"
                "### 删除\n\n1. **叶子节点**：直接删除。\n"
                "2. **只有一个孩子**：用孩子顶替。\n"
                "3. **有两个孩子**：用中序后继替换值，再删除后继。\n\n"
                "> 中序后继保证替换后仍满足 BST 性质。",
            ),
            (
                "平衡树",
                "用旋转把高度压回 O(log n)。",
                "## 平衡树\n\n"
                "AVL 树通过旋转把左右子树高度差限制在 1 以内，从而保证 `h = O(log n)`。\n\n"
                "- LL：右旋\n- RR：左旋\n- LR：先左旋再右旋\n- RL：先右旋再左旋\n\n"
                "旋转的目标不是「把树变好看」，而是恢复高度不变量。",
            ),
        ],
    ),
]

# 主资料引用到哪几个单元，以及定位文案（页码可以按真实课件改）
MAIN_RESOURCE_BINDINGS: list[tuple[str, str]] = [
    ("数组与链表", "第 3–11 页"),
    ("二叉搜索树", "第 12–18 页"),
]


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="把课件目录导入成本地演示数据")
    parser.add_argument("--dir", type=Path, help="课件目录（默认用 ta-backend/samples）")
    parser.add_argument("--samples", action="store_true", help="使用仓库自带的 samples/")
    parser.add_argument("--reset", action="store_true", help="先清空演示账号的课程与资料再导入")
    return parser.parse_args()


def _demo_user(session: Session):
    user = auth_service.get_user_by_username(session, DEMO_USERNAME)
    if user is None:
        user = auth_service.create_user(session, DEMO_USERNAME, DEMO_PASSWORD)
        print(f"已创建演示账号 {DEMO_USERNAME} / {DEMO_PASSWORD}")
    return user


def _reset(session: Session, owner_id: int) -> None:
    for course in course_service.list_courses(session, owner_id):
        nodes = course_service.list_nodes(session, course.id)
        for node in nodes:
            for link in session.exec(
                select(NodeResource).where(NodeResource.node_id == node.id)
            ).all():
                session.delete(link)
        for link in session.exec(
            select(CourseResource).where(CourseResource.course_id == course.id)
        ).all():
            session.delete(link)
        for node in nodes:
            session.delete(node)
        session.delete(course)
    session.commit()

    for resource in resource_service.list_owned(session, owner_id):
        resource_service.delete_resource(session, resource)
    print("已清空演示账号的课程与资料")


def _import_resources(session: Session, owner_id: int, directory: Path):
    imported = []
    for path in sorted(directory.iterdir()):
        if not path.is_file():
            continue
        if path.suffix.lower() not in PARSERS and path.suffix.lower() not in VIDEO_EXTENSIONS:
            continue
        try:
            resource = resource_service.create_resource(
                session, owner_id, path.name, path.stem, path.read_bytes()
            )
        except ServiceError as exc:
            print(f"  跳过 {path.name}：{exc.detail}")
            continue
        imported.append(resource)
        print(f"  导入 {path.name} -> #{resource.id}（{resource.status}）")
    return imported


def _build_course(session: Session, owner_id: int, resources):
    course = course_service.create_course(
        session,
        owner_id,
        CourseCreate(
            title=COURSE_TITLE,
            description=COURSE_DESCRIPTION,
        ),
    )

    main_resource = next(
        (
            item
            for item in resources
            if item.file_ext not in VIDEO_EXTENSIONS and item.file_ext not in {".srt", ".vtt"}
        ),
        None,
    )
    subtitle = next(
        (item for item in resources if item.file_ext in {".srt", ".vtt"}), None
    )
    video = next((item for item in resources if item.file_ext in VIDEO_EXTENSIONS), None)

    units: dict[str, KnowledgeNode] = {}
    order: list[str] = []
    created_nodes: list[KnowledgeNode] = []

    for chapter_index, (chapter_title, chapter_summary, chapter_units) in enumerate(CHAPTERS):
        chapter = course_service.create_node(
            session,
            course.id,
            owner_id,
            NodeCreate(
                title=chapter_title,
                summary=chapter_summary,
                order_index=chapter_index,
            ),
        )
        created_nodes.append(chapter)
        for unit_index, (unit_title, unit_summary, content) in enumerate(chapter_units):
            node = course_service.create_node(
                session,
                course.id,
                owner_id,
                NodeCreate(
                    parent_id=str(chapter.id),
                    order_index=unit_index,
                    title=unit_title,
                    summary=unit_summary,
                    content_md=content,
                    source_resource_id=str(main_resource.id) if main_resource else None,
                ),
            )
            created_nodes.append(node)
            units[unit_title] = node
            order.append(unit_title)

    # 先修关系串成一条链：前一个单元是后一个的先修。
    for index in range(1, len(order)):
        previous = units[order[index - 1]]
        course_service.set_prerequisites(
            session, course.id, units[order[index]].id, [previous.id]
        )

    if main_resource is not None:
        course_service.bind_course_resource(session, course.id, main_resource.id, owner_id)
        for unit_title, locator in MAIN_RESOURCE_BINDINGS:
            node = units.get(unit_title)
            if node is not None:
                course_service.bind_node_resource(
                    session, course.id, node.id, main_resource.id, owner_id, locator
                )

    bst = units.get("二叉搜索树")
    if bst is not None:
        if subtitle is not None:
            course_service.bind_node_resource(
                session, course.id, bst.id, subtitle.id, owner_id, "00:03:20–00:06:10"
            )
        if video is not None:
            course_service.bind_node_resource(
                session, course.id, bst.id, video.id, owner_id, ""
            )

    # 发布前必须全部确认：把章和知识点都标成已确认，再走正式发布流程。
    for node in created_nodes:
        course_service.set_review(
            session, course.id, node.id, owner_id, ReviewStatus.APPROVED
        )
    course_service.publish_course(session, course.id, owner_id)

    return course


def main() -> None:
    args = _parse_args()
    backend_root = Path(__file__).resolve().parents[1]
    directory = args.dir if args.dir is not None else backend_root / SAMPLES_DIRNAME
    if not directory.is_dir():
        raise SystemExit(f"目录不存在：{directory}")

    init_db()
    with Session(enging) as session:
        user = _demo_user(session)
        if args.reset:
            _reset(session, user.id)

        existing = session.exec(
            select(Course).where(
                Course.owner_id == user.id, Course.title == COURSE_TITLE
            )
        ).first()
        if existing is not None:
            print(f"课程「{COURSE_TITLE}」已存在（id={existing.id}），加 --reset 可重建。")
            return

        print(f"导入资料目录：{directory}")
        resources = _import_resources(session, user.id, directory)
        course = _build_course(session, user.id, resources)

        print(
            f"\n完成：课程 id={course.id}，资料 {len(resources)} 份，"
            f"单元 {sum(len(item[2]) for item in CHAPTERS)} 个。"
        )
        print(f"用 {DEMO_USERNAME} / {DEMO_PASSWORD} 登录后打开 /knowledge 即可看到。")


if __name__ == "__main__":
    main()
