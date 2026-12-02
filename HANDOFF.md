# 交接说明 · course / resource 模块

> 最后更新：2026-12-02 · 仓库位置 `D:\projects\ta-new` · 分支 `feat/course-resource`（未推送）

## 一、项目与分工

教学智能体全栈项目，三个子工程：

- `ta-backend/`：FastAPI + SQLModel，业务模块按「一个模块五个文件」组织
- `ta-webui/`：Vue 3 + Pinia，开发环境默认走 `demo/` 假数据
- `PPT-Helper/`：讲稿（设计文档），`node server.js` 本地浏览

四人分工：`auth` / `agent` + `speech` / `webui` / **`course` + `resource`（本模块）**。

## 二、已完成（6 个提交，均在 feat/course-resource）

| 提交 | 内容 |
| --- | --- |
| `cf0686c` | resource 模块：多格式解析、UUID 落盘、片段切片 |
| `2dd94f9` | course 模块：知识树、审阅状态、渐进式披露导出 |
| `5129621` | 接入路由、seed 脚本、示例资料、接口测试 |
| `e4ad42e` | 测试改用仓库内临时目录，修正审阅计数断言 |
| `48072ea` | 折叠块正文去掉与标题重复的首行标题 |
| `5245721` | 忽略 pytest 运行期目录 |

验证结果：**11 个测试通过**；`uvicorn` 启动后 17 个接口；`scripts/seed.py` 端到端跑通
（2 份资料 → 5 个单元 → `knowledge.md` 显示「3/7 已确认」→ 字幕引用定位 `00:03:20–00:06:10`）。

## 三、怎么跑

```powershell
cd D:\projects\ta-new\ta-backend
.\.venv\Scripts\python.exe -m uvicorn main:app --port 8000 --reload   # 8000 是为了对上前端代理
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m scripts.seed --samples                  # 灌演示数据
```

装了 uv 之后等价于 `uv sync` / `uv run dev` / `uv run pytest`。

## 四、接口（15 个）

资源：`GET /resources`、`POST /resources`（multipart：file + title）、`GET /resources/{id}`、
`GET /resources/{id}/content`、`DELETE /resources/{id}`。

课程：`GET /courses`、`POST /courses`、`GET /courses/{id}`、`GET /courses/{id}/units/{unit_id}`、
`POST /courses/{id}/nodes`、`PATCH /courses/{id}/nodes/{node_id}/review`、
`POST /courses/{id}/resources/{rid}`、`POST /courses/{id}/nodes/{nid}/resources/{rid}?locator=`、
`GET /courses/{id}/outline`、`GET /courses/{id}/knowledge.md`。

## 五、关键设计决定

1. **契约以前端 `types/index.ts` 为准**：id 一律字符串；资源状态用 `imported/parsing/ready/failed`；
   课程状态 `draft/verified/published`；资源类型只有 `ppt` / `video`。
2. **解析出口统一是「带定位标记的 Markdown」**：PPT/PDF 出 `## 第 N 页`，字幕出 `## 00:03:20–00:03:24`，
   读取时按 `## ` 切成片段，`locator` 直接就是页码或时间轴（字幕不需要 Whisper 就有时间戳）。
3. **fragments 在读取时切**，id 用「资源 id + 序号」，所以同一份资料多次读取结果稳定，但跨版本不稳定。
4. **树不存 `kind` 列**：叶子=unit，深度 0 的有子节点=chapter，更深=section，由结构推导。
5. **先修存逗号分隔 id，后继不存**：反查「谁的先修里有我」，改一处不会两边不同步。
6. **审阅字段先埋**：`review_status` / `difficulty` / `source_resource_id` 都有列有接口（PATCH review），
   `knowledge.md` 顶部显示「N/M 已确认」，P1 的编辑器可以直接长在这上面。

## 六、已知边界（P0 待做，按优先级）

1. **外键未开**：SQLite 默认不校验外键，删资源/删父节点会留下悬空引用（删资源前做了引用计数拦截，但没有级联）。
2. **解析是同步的**：`parsing` 状态不会真的出现；大文件会撞上前端 15 秒超时。
3. **节点不能改正文**：只有「新增」和「审阅」，改内容要等 P1。
4. 列表没有分页；没有全文检索；fragment id 不稳定（P2 建 `ResourceFragment` 表）。
5. 根目录 `ta.db` 被误提交进 Git（12 KB），建议 `git rm --cached ta.db` 并加根 `.gitignore`。

## 七、环境坑（踩过的，别再踩）

1. **必须 Python 3.14**。`core/errors.py` 里 `_registry: ClassVar[dict[str, type[ServiceError]]] = {}`
   是类体内的前向引用，3.11 直接 `NameError`，3.14 的延迟注解才允许。
2. **`py -0p` 里的 3.14 是坏的**：指向不存在的 `D:\download\python.exe`，`py -3.14` 会报
   `Unable to create process`。真正可用的 3.14 在 `D:\ai\python.exe`（conda）。
3. **本机 pip 会卡死**（TLS/沙箱问题），但 **Python 的 urllib 正常**。
   装依赖的办法：urllib 查 PyPI → 下 wheel → 解压进 `site-packages`（`ta-backend/.venv` 就是这么来的）。
4. **端口错了会以为接口没生效**：后端默认 3000，前端 Vite 代理写死 8000。
5. **测试用 `tests/.runtime/` 而不是 pytest 的 `tmp_path`**：受限环境里系统临时目录会被 ACL 挡住。

## 八、Git 注意事项

- 分支 `feat/course-resource` 还没推送；`main` 上已经有队友的 `agent` 模块（`core/llm.py` + `modules/agent/`）。
- 提交信息格式：`type(scope): 中文描述`，type 用 feat / fix / refactor / docs / test / chore。
- 别提交 `.env`、`ta.db`、`storage/`、`.venv/`（都已在 `.gitignore` 里）。
- 开工前先 `git pull`；`git push` 被拒就先 `git pull --no-rebase` 再推。

## 九、下一步建议

1. **推 PR**：`git push -u origin HEAD`，让队友过一遍那 15 个接口的字段名。
2. **P0 三件**：外键 + 级联 + 环检测；解析改异步（`BackgroundTasks` + 前端轮询）；测试补到 12 个以上。
3. **接真实课件**：`uv run python -m scripts.seed --dir D:\课件\...`，按 PPT 实际页数改
   `scripts/seed.py` 里的 `MAIN_RESOURCE_BINDINGS`。
4. **P1**：节点编辑接口 + 管理端课程编辑器 + LLM 生成知识表草稿（审阅闭环）。