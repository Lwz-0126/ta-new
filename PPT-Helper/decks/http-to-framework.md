# 从传输层到后端框架

接上计网传输层：认识应用层 HTTP 协议，并用 Python 一步步搭出一个简易后端框架

---

## 目录

::: toc
:::

---

::: chapter 一、从传输层迈向应用层：为什么需要 HTTP
你已经学了 TCP 和端口，接下来看看字节流之上如何「好好说话」
:::

---

## 传输层帮我们做完了什么，还缺什么？

在计算机网络的**传输层**，TCP 已经替我们解决了一件非常困难的事：通过 **IP 地址（定位机器）+ 端口号（定位进程）**，在两个程序之间拉起一条**可靠、有序的字节流管道**。

但仅有 TCP 管道，两个程序依然没法顺畅聊天，因为传输层不管两件事：

::: cards 2

### 1. 字节流没有「消息边界」
TCP 只管按顺序送字节，不知道「第一条消息在哪结束、第二条在哪开始」，就像水管里的水流连成一片。

|||

### 2. 字节本身没有「语义」
收到一串二进制数据，接收方不知道对方是想**查数据**还是**删数据**，也不知道正文是纯文本、图片还是 JSON。

:::

> **应用层协议**就是运行在 TCP 管道之上的「对话规矩」：通信双方提前约定好格式，就能听懂彼此。Web 世界最核心的应用层协议就是 **HTTP**。

---

## 一次网页访问里的三层配合

在浏览器输入 `https://api.example.com/users` 并回车，请求会依次经过三个环节：

```mermaid
flowchart LR
  C["浏览器"] --> D["DNS：域名 → IP"]
  D --> T["TCP / TLS：建连与加密"]
  T -- "发送 HTTP 请求" --> S["后端服务（监听端口）"]
  S -- "返回 HTTP 响应" --> C
```

::: cards 3

### DNS（查电话簿）
传输层只认 IP 地址，人只记得域名；DNS 负责把 `api.example.com` 翻译成类似 `93.184.216.34` 的 IP。

|||

### TCP 与 TLS（铺加密管道）
TCP 三次握手建立可靠连接（HTTP 默认 80 端口，HTTPS 默认 443）；TLS 在外面套一层加密，防止中途被窃听。

|||

### HTTP（管道里的对话）
连接建好后，双方按 HTTP 约定的文本格式**一问一答**：永远由客户端先发请求，服务端处理后返回响应。

:::

---

## HTTP 报文：约定好格式的纯文本

在 HTTP/1.1 中，跑在 TCP 管道里的其实就是一段格式固定的纯文本，请求和响应都分成**起始行、头部、空行、正文**四段：

::: cols 1fr 1fr

### HTTP 请求
```http
POST /users?notify=true HTTP/1.1
Host: api.example.com
Content-Type: application/json
Content-Length: 27

{"name": "Alice", "age": 30}
```

- **请求行**：`方法 + 路径与查询参数 + 版本`
- **请求头**：一行一个 `Key: Value`
- **空行（`\r\n\r\n`）**：明确标出「头部结束了」

|||

### HTTP 响应
```http
HTTP/1.1 201 Created
Content-Type: application/json
Content-Length: 28

{"id": 42, "name": "Alice"}
```

- **状态行**：`版本 + 状态码 + 原因短语`
- **`Content-Length`**：告诉接收方正文共有多少字节，正好解决 TCP 字节流**无边界**的问题

:::

---

## 方法与路径：表达「对谁做什么」

请求行里的**方法**说明你想执行的动作，**路径与查询参数**说明你要操作的目标：

::: cols 1.15fr 1fr

| 方法 | 语义 | 幂等 |
| --- | --- | :---: |
| `GET` | 读取资源，不改变服务端状态 | 是 |
| `POST` | 创建资源或提交数据 | 否 |
| `PUT` | 整体替换资源 | 是 |
| `PATCH` | 局部修改资源 | 不一定 |
| `DELETE` | 删除资源 | 是 |

> **幂等**意味着同一请求发一次和发十次结果相同，决定了超时后客户端能否安全重试。

|||

### 拆解一个 URL

```text
/users/42?fields=name&lang=zh
└──┬──┘└┬┘└────────┬────────┘
 资源集合 ID      查询参数
```

- **路径（Path）** 标识具体资源，`/users/42` 里的 `42` 叫**路径参数**。
- **查询参数（Query）** 跟在 `?` 后面，常用于过滤、分页和排序。
- **正文（Body）** 传递结构化数据，现代接口普遍用 JSON。

:::

---

## 状态码、头部与「无状态」

::: cols 1fr 1fr

### 状态码：先看第一位
- **`2xx` 成功**：`200` 正常、`201` 创建成功、`204` 无返回体
- **`3xx` 跳转/缓存**：`301/302` 重定向、`304` 命中缓存
- **`4xx` 客户端问题**：`400` 参数错、`401` 未登录、`403` 无权限、`404` 不存在、`422` 校验失败
- **`5xx` 服务端问题**：`500` 服务器内部崩溃

|||

### 最常见的几个请求头
- **`Content-Type`**：说明正文是什么格式（如 `application/json`）。
- **`Content-Length`**：正文的字节数，用于划分消息边界。
- **`Authorization` / `Cookie`**：携带身份凭证。

::: tip
HTTP 是**无状态**的：协议本身不记住你上一秒是谁。所以登录态需要客户端每次在请求头里重新带上凭证。
:::

:::

---

## 回到代码视角：后端到底要干哪些活？

操作系统通过传输层的 **Socket** 交给 Python 程序的，只是一串原始字节（`bytes`）。要把这串字节变成好维护的业务接口，后端必须解决六件事：

::: cards 3

### 1. 网络监听与报文解析
用 Socket 监听端口，按 `\r\n` 拆出方法、路径、请求头和正文，再把响应拼回合法报文。

|||

### 2. 路由分发
把 `GET /users/42`、`POST /users` 准确派发给对应的处理函数，未知路径返回 `404`。

|||

### 3. 参数提取与校验
从路径、查询串和 JSON 正文取出数据并转换类型，格式不对时给出清晰报错。

|||

### 4. 统一异常处理
业务出错返回可读的 `4xx`，未预期崩溃兜底为 `500`，全站错误格式一致。

|||

### 5. 横切逻辑（中间件）
日志、耗时统计、CORS 跨域头这类所有接口都要做的事，集中在一处处理。

|||

### 6. 公共依赖复用
数据库连接、当前登录用户等前置准备，按需注入接口并在请求结束后自动清理。

:::

> **后端框架的作用，就是把这六件重复工作沉淀成通用管道，让你只专注写业务逻辑。** 下面我们用纯 Python 一步步把它搭出来。

---

::: chapter 二、动手前先补两样 Python 语法
后面搭框架会反复用到几个 Python 进阶特性，先花两分钟把「黑魔法」拆开看
:::

---

## 语法预热（一）：类型注解与 `@dataclass`

::: cols 1fr 1fr

### 类型注解（Type Hints）
```python
def greet(name: str, age: int = 18) -> str:
    return f"{name} ({age})"
```

- Python 是动态类型语言，写上 `: str`、`: int` **并不会**在运行时自动拦截错误类型。
- 它像贴在参数上的「标签」，除了方便人读和编辑器补全，**框架还可以在运行时读取这些标签**，替你自动转换和校验数据。

|||

### `@dataclass`：少写样板代码
```python
from dataclasses import dataclass

@dataclass
class User:
    name: str
    age: int

u = User("Alice", 20)   # 自动生成了 __init__
```

- 定义专门用来「装数据」的类（如后面的 `Request`、`Response`）时，加上 `@dataclass`，Python 会自动帮你生成 `__init__` 和打印方法。

:::

---

## 语法预热（二）：函数一等对象与装饰器

很多新手第一次见 `@app.get("/ping")` 觉得很神秘，其实它只是 Python 里一个非常朴素的语法糖：

::: cols 1fr 1fr

### 在 Python 里，函数也是普通值
```python
def ping():
    return "pong"

routes = {}
routes["/ping"] = ping   # 函数可以放进字典
print(routes["/ping"]()) # 以后再按名字取出来调用
```

因为函数可以像数字、字符串一样被**传参、存入字典、作为返回值**，框架才能把「路径」和「处理函数」登记到一张路由表里。

|||

### `@装饰器` 的等价写法
```python
# 你写的语法糖：
@app.get("/ping")
def ping():
    return "pong"

# Python 实际执行的等价代码：
def ping():
    return "pong"
ping = app.get("/ping")(ping)
```

`app.get("/ping")` 返回一个登记函数，立刻把 `ping` 塞进路由表，再把 `ping` 原样还给你。

:::

---

::: chapter 三、第一步：用 Socket 听懂 HTTP
把传输层学过的 Socket 写成代码，让 Python 进程真正收发 HTTP 报文
:::

---

## Step 1：最原始的 TCP 服务器

只要往 TCP 连接里写出符合 HTTP 规范的文本，浏览器和 `curl` 就会把它当成一个真正的 Web 服务器：

::: cols 1.3fr 1fr

```python
import socket

# AF_INET = IPv4，SOCK_STREAM = TCP 字节流
server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
server.bind(("127.0.0.1", 8000))  # 绑定本机 8000 端口
server.listen(128)                # 开始监听连接

while True:
    conn, _ = server.accept()     # 等待客户端 TCP 三次握手完成
    with conn:
        raw = conn.recv(4096)     # 从管道读取原始字节
        body = b"Hello, HTTP!"
        response = (
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: text/plain; charset=utf-8\r\n"
            + f"Content-Length: {len(body)}\r\n\r\n".encode()
            + body
        )
        conn.sendall(response)    # 写回 HTTP 响应字节
```

|||

### 这段代码连上了计网课本

用 `curl -i http://127.0.0.1:8000` 已经能看到 `200 OK` 和 `Hello, HTTP!`。

但它离「写业务」还很远：
- `raw` 是一整块 `bytes`，方法、路径和头部全混在一起。
- 状态行、`\r\n\r\n` 和 `Content-Length` 全靠手工拼接。
- 无论访问什么路径，都只会回同一句话。

:::

---

## Step 2：把字节流封装成 `Request` 与 `Response`

用刚学过的 `@dataclass` 定义结构化对象：进来时把 `bytes` 解析成 `Request`，出去时让 `Response` 自己拼回字节流：

::: cols 1.25fr 1fr

```python
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlsplit

@dataclass
class Request:
    method: str
    path: str
    query: dict[str, str]
    headers: dict[str, str]
    body: bytes

def parse_request(raw: bytes) -> Request:
    head, _, body = raw.partition(b"\r\n\r\n")     # 空行切分头与体
    lines = head.decode("utf-8").split("\r\n")
    method, target, _ = lines[0].split(" ", 2)     # 拆出请求行
    url = urlsplit(target)
    query = {k: v[0] for k, v in parse_qs(url.query).items()}
    headers = {}
    for line in lines[1:]:
        k, _, v = line.partition(":")
        headers[k.strip().lower()] = v.strip()
    return Request(method, url.path, query, headers, body)
```

|||

```python
import json
from http import HTTPStatus

@dataclass
class Response:
    body: bytes = b""
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)

    @classmethod
    def json(cls, data, status: int = 200) -> "Response":
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        return cls(raw, status, {"Content-Type": "application/json; charset=utf-8"})

    def to_bytes(self) -> bytes:
        reason = HTTPStatus(self.status).phrase
        hdrs = {"Content-Length": str(len(self.body)), **self.headers}
        head = f"HTTP/1.1 {self.status} {reason}\r\n" + "".join(
            f"{k}: {v}\r\n" for k, v in hdrs.items()
        )
        return (head + "\r\n").encode("utf-8") + self.body
```

::: tip
这一层就是 **ASGI 服务器**（如 Uvicorn）的雏形：把 Socket 和报文编解码封在底层，上层从此不再碰 `\r\n`。
:::

:::

---

::: chapter 四、第二步：让写接口像写普通函数
用装饰器、正则表达式和运行时反射，一步步去掉重复的胶水代码
:::

---

## Step 3：路由表与装饰器

如果用 `if req.path == "/ping": ... elif ...` 分发请求，接口一多就会乱成一团。借助刚才预热过的**装饰器**，我们把路径和处理函数登记到路由表里：

::: cols 1.25fr 1fr

```python
class MiniApp:
    def __init__(self):
        self.routes = {}   # 键: (方法, 路径) -> 值: 处理函数

    def route(self, method: str, path: str):
        def decorator(func):
            self.routes[(method.upper(), path)] = func
            return func
        return decorator

    def get(self, path: str):
        return self.route("GET", path)

    def post(self, path: str):
        return self.route("POST", path)

    def handle(self, req: Request) -> Response:
        handler = self.routes.get((req.method, req.path))
        if handler is None:
            return Response.json({"detail": "Not Found"}, status=404)
        return handler(req)
```

|||

### 使用方式瞬间清爽起来

```python
app = MiniApp()

@app.get("/ping")
def ping(req: Request) -> Response:
    return Response.json({"ok": True})
```

- 新增接口只需多写一个函数并贴上装饰器，不用改中央分发逻辑。
- 主循环只剩三行：`req = parse_request(raw)` → `res = app.handle(req)` → `conn.sendall(res.to_bytes())`。

:::

---

## Step 4：用正则提取动态路径参数

真实业务里，路径经常包含动态 ID（如 `/users/42`、`/users/99`），不可能为每个数字写一条静态路由。我们把 `/users/{user_id}` 编译成带名字的正则表达式：

::: cols 1.25fr 1fr

```python
import re

def compile_path(pattern: str) -> re.Pattern:
    # 把 {user_id} 替换成命名分组 (?P<user_id>[^/]+)
    # [^/]+ 表示「除了斜杠以外的任意非空字符」
    regex = re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", pattern)
    return re.compile(f"^{regex}$")

# 路由表改为列表，保存 (method, regex, handler)
class MiniApp:
    def __init__(self):
        self.routes = []

    def route(self, method: str, path: str):
        pattern = compile_path(path)
        def decorator(func):
            self.routes.append((method.upper(), pattern, func))
            return func
        return decorator
```

|||

### 匹配过程一目了然

当 `GET /users/42?verbose=1` 进来时：

1. 依次检查 `method` 相同的路由正则。
2. `^/users/(?P<user_id>[^/]+)$` 命中！
3. 命名分组的好处：`match.groupdict()` 直接吐出字典 `{"user_id": "42"}`。
4. 再加上 `req.query` 里的 `{"verbose": "1"}`，请求数据全部就位。

::: warn
此时 `user_id` 还是字符串 `"42"`。如果每个接口都手动 `int(...)` 和 `json.loads(...)`，重复代码依然很多。
:::

:::

---

## 语法小插曲：在运行时「偷看」函数签名

前面说过，Python 的类型注解只是贴在参数上的标签。怎么在程序跑起来时把这些标签读出来？答案是标准库 `inspect`（运行时反射）：

::: cols 1.2fr 1fr

```python
import inspect

def get_user(user_id: int, page: int = 1):
    ...

sig = inspect.signature(get_user)
for name, param in sig.parameters.items():
    print(name, "->", param.annotation, "默认:", param.default)
```

运行输出：
```text
user_id -> <class 'int'> 默认: <class 'inspect._empty'>
page    -> <class 'int'> 默认: 1
```

|||

### 这一步揭开了框架的核心秘密

只要拿到用户写的函数对象 `handler`，框架就能在运行时知道：

- 这个函数需要哪几个参数？
- 每个参数期望是什么类型（`int`、`str`、`dict`）？
- 哪些参数是必填的，哪些有默认值？

有了这份「清单」，框架就能替你把 HTTP 里的字符串自动转成目标类型，再传给函数！

:::

---

## Step 5：基于类型注解的自动解析与校验

把刚才的 `inspect.signature` 放进调用环节，自动完成「取值 → 类型转换 → 调用函数 → 打包 JSON 响应」：

::: cols 1.3fr 1fr

```python
def call_handler(handler, req: Request, path_params: dict[str, str]):
    sig = inspect.signature(handler)
    kwargs = {}
    for name, param in sig.parameters.items():
        ann = param.annotation
        if name in path_params:                # 1. 路径参数
            raw = path_params[name]
            kwargs[name] = ann(raw) if ann is int else raw
        elif ann is dict:                      # 2. JSON 请求体
            kwargs[name] = json.loads(req.body.decode("utf-8"))
        elif name in req.query:                # 3. 查询参数
            raw = req.query[name]
            kwargs[name] = ann(raw) if ann is int else raw
        elif param.default is not inspect.Parameter.empty:
            kwargs[name] = param.default
        else:
            raise ValueError(f"缺少必填参数: {name}")

    result = handler(**kwargs)
    return result if isinstance(result, Response) else Response.json(result)
```

|||

### 看看业务代码变成了什么样

```python
@app.get("/users/{user_id}")
def get_user(user_id: int, page: int = 1):
    return {"user_id": user_id, "page": page}

@app.post("/users")
def create_user(payload: dict):
    return {"created": payload}
```

- 业务函数彻底不用碰 `Request` 和 `Response`。
- 请求 `/users/abc` 时，`int("abc")` 直接抛出 `ValueError`，挡在业务逻辑之外。
- 直接 `return` 普通字典，框架自动转 JSON。

:::

---

::: chapter 五、第三步：异常兜底、中间件与依赖注入
接口从 2 个变成 50 个后，框架如何统一管理错误处理、日志和鉴权
:::

---

## Step 6：统一异常处理

如果每个接口都自己 `try/except` 拼错误 JSON，很快就会出现五花八门的错误格式。我们在 `MiniApp.handle()` 最外层加一道统一兜底：

::: cols 1.25fr 1fr

```python
class HTTPError(Exception):
    def __init__(self, status: int, code: str, detail: str):
        self.status = status
        self.code = code
        self.detail = detail

def handle(self, req: Request) -> Response:
    try:
        handler, path_params = self.match(req)
        return call_handler(handler, req, path_params)
    except HTTPError as e:
        return Response.json({"code": e.code, "detail": e.detail}, e.status)
    except (ValueError, json.JSONDecodeError) as e:
        return Response.json({"code": "INVALID_INPUT", "detail": str(e)}, 400)
    except Exception:
        return Response.json({"code": "INTERNAL_ERROR", "detail": "服务器内部错误"}, 500)
```

|||

### 业务层从此只表达语义

```python
@app.get("/users/{user_id}")
def get_user(user_id: int):
    user = USERS.get(user_id)
    if user is None:
        raise HTTPError(404, "USER_NOT_FOUND", "用户不存在")
    return user
```

- **业务异常**：直接 `raise`，外层统一转成标准 JSON。
- **入参异常**：类型转换或 JSON 解析失败，统一归口 `400`。
- **未知异常**：统一返回 `500`，绝不把代码堆栈泄露给外部。

:::

---

## Step 7：中间件（洋葱模型与闭包）

想给**所有接口**都加上「统计耗时」或「CORS 跨域头」，总不能每个函数复制粘贴一遍。我们可以用一个外层函数包住下一层处理函数（**闭包**），层层嵌套形成**中间件**：

::: cols 1.2fr 1fr

```python
import time

# 中间件接收当前请求和「下一层函数」call_next
def timing_middleware(req: Request, call_next) -> Response:
    start = time.perf_counter()       # 1. 请求进入前
    res = call_next(req)              # 2. 交给下一层或路由
    cost_ms = (time.perf_counter() - start) * 1000
    res.headers["X-Process-Time"] = f"{cost_ms:.1f}ms"
    return res                        # 3. 响应返回前

# 把多个中间件像洋葱一样逐层包在核心分发函数外面
def build_pipeline(self):
    handler = self.dispatch
    for mw in reversed(self.middlewares):
        next_fn = handler
        handler = lambda req, mw=mw, n=next_fn: mw(req, n)
    return handler
```

|||

### 请求穿过洋葱的路径

```mermaid
flowchart LR
  R["请求"] --> M1["日志中间件（前）"]
  M1 --> M2["CORS 中间件（前）"]
  M2 --> H["路由与业务"]
  H --> M2B["CORS（加响应头）"]
  M2B --> M1B["日志（记耗时）"]
  M1B --> O["响应"]
```

每一层都在**进门前**和**出门前**各拥有一次切入机会，彼此解耦、顺序可控。

:::

---

## 语法小插曲：`yield` 为什么能实现「自动清理」？

接下来要做「自动打开并关闭数据库连接」。普通函数一旦 `return` 就彻底结束了，但带 `yield` 的函数（**生成器**）可以**暂停在半路，等别人用完再继续往下走**：

::: cols 1.15fr 1fr

```python
def get_db():
    db = open_db()         # ① 准备资源
    try:
        yield db           # ② 暂停！把 db 交给接口使用
    finally:
        db.close()         # ③ 接口结束后唤醒，必定执行清理
```

框架调用它的方式：
```python
gen = get_db()
db = next(gen)             # 执行到 yield 暂停，拿到 db
try:
    result = handler(db)   # 运行业务接口
finally:
    gen.close()            # 触发 finally，安全关闭连接
```

|||

### 执行顺序一目了然

::: timeline
1. **调用 `next(gen)`**：执行 `open_db()`，遇到 `yield db` 暂停，把 `db` 递给业务函数。
2. **执行业务函数**：接口安心读写数据库，完全不用操心关闭连接。
3. **调用 `gen.close()`**：无论接口正常返回还是中途抛异常，`finally` 里的 `db.close()` 都会被执行。
:::

:::

---

## Step 8：依赖注入（`Depends`）

「校验登录态」「获取数据库会话」这类逻辑，不是所有接口都要（用中间件太粗），每个函数手动调又重复。把刚学过的 `yield` 接进参数解析，就得到了极简版 `Depends`：

::: cols 1.3fr 1fr

```python
class Depends:
    def __init__(self, func):
        self.func = func

# 在 call_handler 的参数解析循环里补上这一分支：
if isinstance(param.default, Depends):
    dep = param.default.func(req)
    if inspect.isgenerator(dep):       # 如果是 yield 生成器
        kwargs[name] = next(dep)       # 拿到前半段准备好的资源
        cleanups.append(dep)           # 接口结束后在 finally 里 close()
    else:
        kwargs[name] = dep
```

```python
def get_current_user(req: Request) -> str:
    token = req.headers.get("authorization", "")
    if not token.startswith("Bearer "):
        raise HTTPError(401, "UNAUTHORIZED", "请先登录")
    return verify_token(token[7:])
```

|||

### 接口声明依赖，框架负责接线

```python
@app.get("/me")
def read_me(user: str = Depends(get_current_user)):
    return {"current_user": user}
```

- **按需生效**：公开接口不写，受保护接口加一个参数即可。
- **自动回收**：配合 `yield`，数据库连接开闭全由框架兜底。
- **易于测试**：测试时只需替换依赖函数，不用改业务代码。

:::

---

::: chapter 六、拼出全貌：从迷你框架到生产级框架
把 8 个步骤连成一条管道，再对照 FastAPI 看真实工程补上了哪些拼图
:::

---

## 一次请求在框架里的完整旅程

把前面的 8 个步骤串起来，你已经看清了所有主流后端框架的共同骨架：

```mermaid
flowchart LR
  B["TCP 字节流"] --> P["报文解析"]
  P --> MW1["中间件（前）"]
  MW1 --> RT["路由匹配"]
  RT --> DI["参数校验 & 依赖注入"]
  DI --> FN["业务函数"]
  FN --> ER["序列化 / 异常兜底"]
  ER --> MW2["中间件（后）"]
  MW2 --> OUT["HTTP 响应"]
```

::: tip
**一句话看懂后端框架**：它把「TCP 字节流 ↔ Python 函数调用」之间所有通用、易错的环节做成一条标准管道，让你只用把精力放在中间那个**业务函数**上。
:::

---

## 迷你框架 vs FastAPI：每一步的真实对应

我们用一百多行纯 Python 搭出的每个部件，在现代框架 FastAPI（以及本项目的 `ta-backend`）里都有直接对应：

| 我们亲手搭的部件 | FastAPI 生态中的对应实现 | 生产级增强点 |
| --- | --- | --- |
| Step 1–2：Socket 与报文解析 | **Uvicorn**（ASGI 服务器） | 异步事件循环、多 Worker、HTTP/1.1 持久连接 |
| Step 3–4：路由与正则匹配 | **Starlette** 路由 + `APIRouter` | 前缀分组、按业务模块拆分路由文件 |
| Step 5：类型注解解析与校验 | **Pydantic** 数据模型 | 递归校验嵌套对象、约束规则、精确到字段的 422 报错 |
| Step 6：统一异常处理 | `@app.exception_handler` | 全局收敛 `ServiceError`、校验错误与未预期异常 |
| Step 7：洋葱中间件 | `app.add_middleware` | 内置 CORS、GZip 压缩、受信任主机校验 |
| Step 8：`Depends` + `yield` | FastAPI **依赖注入系统** | 支持嵌套依赖、同请求结果缓存、测试期替换依赖 |

---

## 生产级框架还多做了哪些事

自己写一百行代码足以理解原理，但真正上线还需要解决三个绕不开的工程难题：

::: cards 3

### 1. 并发与协议细节
刚才的 `while True` 一次只能服务一个连接；真实服务需要 `async/await` 事件循环与多进程 Worker，同时要正确处理分块传输、大文件上传、SSE 流式输出与 WebSocket。

|||

### 2. 自动接口文档（OpenAPI）
既然框架已经通过类型注解知道了每个接口的入参和出参，FastAPI 顺手把这些元数据生成了标准 OpenAPI 规范和可交互的 `/docs` 页面，前后端联调不再靠口头对齐。

|||

### 3. 安全与工程化配套
包括请求体大小限制、防慢速连接攻击、应用启停生命周期钩子（`lifespan` 建表与释放连接池），以及不启动端口就能直接测路由的 `TestClient`。

:::

> 看完原理后，按 `L` 或点击 [返回文档地图](./) 继续阅读后端骨架与业务模块讲稿。
