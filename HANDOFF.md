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
3. **片段落表**：解析成功后整批写入 `ResourceFragment`，接口片段 id 用自增主键，重新解析前保持稳定。
4. **树不存 `kind` 列**：叶子=unit，深度 0 的有子节点=chapter，更深=section，由结构推导。
5. **先修存逗号分隔 id，后继不存**：反查「谁的先修里有我」，改一处不会两边不同步。
6. **审阅字段先埋**：`review_status` / `difficulty` / `source_resource_id` 都有列有接口（PATCH review），
   `knowledge.md` 顶部显示「N/M 已确认」，P1 的编辑器可以直接长在这上面。

## 六、已知边界（2026-12 更新）

已解决：外键、异步解析与重启恢复、节点编辑/删除/解绑/删课程/发布/LLM 生成草稿、
片段表、列表分页与关键词过滤；PDF layout 模式 / 按页去重 / 重新解析；
上传勾选自动生成与一键生成；**审核闸门**（未发布/未确认内容默认不可见，Agent 也只读已发布+已确认；
发布后改内容需先撤回发布，改过的节点自动退回待确认；建课强制草稿）；课程标题/简介可编辑；
资料重复上传拦截、替换文件、打开原件并跳页、片段人工修正、详情片段分页；
PPTX 图表/SmartArt/讲稿备注/页眉页脚过滤，PDF 重复页眉页脚与页码清理；启动时把中断的
「解析中 / 生成中」任务标成失败并写明原因。
前端已补：课程与资料列表的搜索 / 加载更多；审阅页可编辑节点的先修、同层排序与主要来源资料。
知识点页与审阅页新增「来源原页」：按 locator 展示 PDF / PPTX 的页面缩略图并可放大；PDF 用
`pypdfium2`，PPTX 用本机 Microsoft PowerPoint 导出，缓存到 `storage/previews`。
生成草稿时模型会同时产出**难度、先修关系、资料定位**（后继由先修自动推导，资料定位落成
`NodeResource.locator`）；生成模型可用 `GENERATION_MODEL` 单独指定（DeepSeek 当前最强是
`deepseek-flash`，即 V4.1 Flash；单次超时 `GENERATION_TIMEOUT_SECONDS`，默认 180 秒）。
新接口：`PATCH /courses/{id}`、`POST /courses/{id}/unpublish`、`PUT/GET /resources/{id}/file`、
`PATCH /resources/{id}/fragments/{fid}`、`GET /resources/{id}/pages/{page}`。

仍待处理：

1. **角色**：登录统一返回 `role=admin`，没有真正的角色表；`verified` 中间状态仍未使用。
2. **仍抽不到的**：PDF 里的图表 / SmartArt 是图片，纯文本抽取拿不到（需要 OCR/视觉模型）；
   扫描件同样；`.docx` 未支持；视频仍只有「已导入」。现在「来源原页」可以把整页图显示出来，
   但 Agent 仍只读文本；图片要进入 Agent 需要图注/alt 或视觉模型。
3. **生成草稿**：需要可用的模型配置；课程已有节点时拒绝生成；只取正文前 12000 字。
   本机已接入 DeepSeek（`.env` 不入库）：生成使用 `deepseek-flash`（即 V4.1 Flash，已强于 V4 Pro；
   `deepseek-v4-pro` 已进入下线/路由阶段）；单次生成约十几秒到几十秒。
4. 前端 `stores.test.ts` 里 7 个 chat 相关用例是旧债（与 course/resource 无关，合并前已失败）。
5. 根目录/后端 `ta.db` 不要提交（已在 `.gitignore`）。
6. **来源原页预览**：PPTX 页面需要 Windows + 本机 Microsoft PowerPoint（首次导出整份幻灯片后缓存）；
   如果 PowerPoint 本身打不开该 PPTX（部分旧课件会出现），预览也会失败，需要先修复/另存；
   目前只按整页/幻灯片展示，不做图注级裁图；预览接口仍按资料所有者校验。

## 七、环境坑（踩过的，别再踩）

1. **必须 Python 3.14**。`core/errors.py` 里 `_registry: ClassVar[dict[str, type[ServiceError]]] = {}`
   是类体内的前向引用，3.11 直接 `NameError`，3.14 的延迟注解才允许。
2. **`py -0p` 里的 3.14 是坏的**：指向不存在的 `D:\download\python.exe`，`py -3.14` 会报
   `Unable to create process`。真正可用的 3.14 在 `D:\ai\python.exe`（conda）。
3. **本机 pip 会卡死**（TLS/沙箱问题），但 **Python 的 urllib 正常**。
   装依赖的办法：urllib 查 PyPI → 下 wheel → 解压进 `site-packages`（`ta-backend/.venv` 就是这么来的）。
4. **端口可能被 Windows 保留**：若绑定端口报 WinError 10013，用
   `netsh interface ipv4 show excludedportrange protocol=tcp` 查看保留段；后端可换 8000 启动，
   前端在 `.env.local` 设 `VITE_API_PROXY_TARGET=http://127.0.0.1:8000` 即可（`vite.config.ts` 支持覆盖，默认仍是 3000）。
5. **测试用 `tests/.runtime/` 而不是 pytest 的 `tmp_path`**：受限环境里系统临时目录会被 ACL 挡住。

## 八、Git 注意事项

- 模块已合并进 `main`；2026-12 起直接在 `main` 开发与推送（推前先 `git pull --rebase`），`feat/course-resource` 可删。
- 提交信息格式：`type(scope): 中文描述`，type 用 feat / fix / refactor / docs / test / chore。
- 别提交 `.env`、`ta.db`、`storage/`、`.venv/`（都已在 `.gitignore` 里）。
- 开工前先 `git pull`；`git push` 被拒就先 `git pull --no-rebase` 再推。

## 九、下一步建议

1. **角色体系**：给 `User` 加 `role`，登录不再硬编码 admin。
2. **前端补全**：知识库页展示审阅状态、`verified` 状态流转、列表“加载更多”。
3. **解析质量**：PPTX 页眉/页脚过滤、图表/SmartArt 抽取；`guess_genre` 已去掉「答案」误判，可再按标题/占位符加权。
4. **生成草稿的打磨**：生成前清空确认、预览草稿再落库、失败重试提示。
5. **接真实课件**：`uv run python -m scripts.seed --dir D:\课件\...`，按 PPT 实际页数改
   `scripts/seed.py` 里的 `MAIN_RESOURCE_BINDINGS`。