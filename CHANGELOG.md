# Changelog

## [0.0.4] - 2027-01-02

Tape 可以整盘删掉，可以直接存进宿主已有的 SQLAlchemy 数据库，模型的输出可以校验成宿主的类型，对话的接口也能进 OpenAPI。用 `PgMedium` 的、自己写介质的、把 `functools.partial` 交给 `tool()` 的宿主需要改动才能升级，其余不受影响。磁带的格式不变，0.0.3 录下的 Tape 可以直接读，PostgreSQL 里的要先改列类型，见「移除」。

### 新增

- `silo.delete(name)`：删掉整盘 Tape，删一盘不存在的不报错，中途失败时再删一次即可。正在这盘带上运行的一轮会在下一次录入时得到 `TapeNotFound`
- SQLAlchemy 介质 `SqlalchemyMedium`，支持 PostgreSQL 和 SQLite，直接用宿主的 engine，两张表登记进宿主的 `MetaData`，随 `create_all` 或 Alembic 建出，依赖是可选的 `tapehead[sqlalchemy]`
- 结构化输出 `tapehead.structured`：`once` 跑一轮，返回按宿主的类型校验过的对象，`structured` 在保留增量的同时在末尾多交出一条 `Structured`，不合类型时抛出 `InvalidOutput`，不需要额外的依赖
- `vllm` 的 `response_format` 可以直接给 pydantic 的类型，给字典时照旧原样交给请求
- `FrameSchema` 和 `DeltaSchema`：在 FastAPI 的接口上标注 Frame 和 Delta，前端的类型可以从 OpenAPI 生成，在 `tapehead.schema`，依赖是可选的 `tapehead[schema]`
- 顶层导出 `TapeExists`、`TapeNotFound`、`TapeConflict`

### 变更

- `Medium` 多了 `delete`，`append` 在标签不存在时要抛出 `TapeNotFound`，一帧不留。自己写介质的宿主需要补上这两处
- `tool()` 拒绝 `functools.partial`，抛出 `TypeError`。它绑上的关键字参数仍会出现在给模型看的参数里，模型可以改写宿主绑的值，改用闭包或绑定方法

### 修复

- 每个请求都构造工具的宿主，内存会缓慢增长，每次 `tool()` 约 200 字节。原因在 msgspec，最低版本提高到已经修复的 0.23.0

### 移除

- `PgMedium` 和 `tapehead[pg]`，改用 `SqlalchemyMedium`：`Silo(PgMedium(pool))` 改为 `Silo(SqlalchemyMedium(engine, Base.metadata))`，驱动由宿主自己安装。表名不变，内容列从 `json` 变成 `text`，已有的表要先执行下面两句，否则读不出来，录下的内容不会变：

  ```sql
  ALTER TABLE tape_labels ALTER COLUMN label TYPE text;
  ALTER TABLE tape_frames ALTER COLUMN frame TYPE text;
  ```

## [0.0.3] - 2026-12-07

来自第一个宿主的接入反馈，宿主不必再自己写 Provider，并多了两种介质。宿主需要改动才能升级，磁带的格式不变，0.0.2 录下的 Tape 可以直接读。

### 新增

- 顶层导出宿主最常用的名字：`Head`、`Silo`、`Label`、`Frame`、`tool`、`ToolDefinition`、`Model`、`ContextOverflow`，以及各种 Delta 和 Message，其余仍从各自的子模块导入
- S3 介质 `S3Medium`，一批帧是一个对象，靠条件写入 `If-None-Match: *` 保证单写，AWS S3、Ceph RGW、MinIO 都可用，`S3Store` 由宿主传入，依赖是可选的 `tapehead[s3]`
- DuckDB 介质 `DuckdbMedium`，字节原样存成 BLOB，一批帧由一条 INSERT 写入，连接由宿主传入，可以与宿主自己的表共用一个数据库，依赖是可选的 `tapehead[duckdb]`
- `vllm`：给出 vLLM 上的一个 Model，内网的模型都部署在它上面，随 `tapehead[vllm]` 安装，宿主不必再自己写

### 变更

- `Silo.create` 接收名字而不是 Label，创建时间由 Silo 填写：`silo.create(Label(name=..., created_at=time.time()))` 改为 `silo.create(name)`
- Provider 改名为 Model，并且从带 `stream` 方法的对象变成一个函数：给它上下文和工具定义，它流出一次生成的增量。相应地 `tapehead.provider` 变成 `tapehead.model`，`Head` 的第一个参数叫 `model`

## [0.0.2] - 2026-11-30

TapeHead 本身成为 Core，Tape 成为架在 Medium 之上的类，并有了数据库介质。宿主需要改动才能升级，磁带的文件格式不变，0.0.1 录下的 Tape 可以直接读。

### 新增

- `Medium`：介质要填的唯一形状，四个方法，只存取字节，不认识 Label 和 Frame
- SQLite 介质 `SqliteMedium`，所有 Tape 在同一个数据库文件里，只用标准库
- PostgreSQL 介质 `PgMedium`，连接池由宿主传入，驱动是可选依赖 `tapehead[pg]`
- 单写成为 Tape 的规则：另一个写入方录入之后，过期的 Tape 再录入会被拒绝
- `TapeExists`、`TapeNotFound`、`TapeConflict`，所有介质抛出同样的异常

### 变更

- 取消 `core` 与 `kit` 的分层：`tapehead.core.*` 改为 `tapehead.*`，`tapehead.kit.tool` 并入 `tapehead.tool`，`tapehead.kit.skill` 改为 `tapehead.skill`
- `Tape` 与 `Silo` 从形状变成具体的类，介质退到它们之下：`FsSilo(directory)` 改为 `Silo(FsMedium(directory))`，`MemSilo()` 改为 `Silo(MemMedium())`
- 打开不存在的 Tape 抛出 `TapeNotFound`，重名抛出 `TapeExists`，不再是 `FileNotFoundError`、`KeyError` 和 `FileExistsError`
- `record` 返回即落盘，不再需要宿主或 Head 另行 flush
- 一批 Event 要么全部录下，要么一帧不留
- 文件介质每次录入把整批一次写入并落盘，进程崩溃不再留下半批

### 移除

- `Tape.flush` 与 `Tape.close`，资源归介质和创建它的宿主
- `tapehead.testing`，介质的契约改由仓库内的测试对着真实介质验证
- read 工具，内置工具等业务需求出现后再做
- `YieldReason` 中从未被产生过的 `cancelled`
- `examples/`

## [0.0.1] - 2026-10-13

首个版本。

### 新增

- Tape：只追加的事实记录，由 Frame 和 Label 组成，内存与文件两种介质
- Event：`Configured`、`Prompted`、`Generated`、`Aborted`、`Dispatched`、`Returned`、`Yielded`、`Compacted`、`Pruned`
- Head：从 Tape 回放出上下文，驱动模型与工具，把结果录回 Tape，带步数上限
- 回放：`play` 把 Frame 投影成模型的输入，任意一次模型调用的输入都能从它之前的前缀还原
- 中断修复：下一轮开始前为被打断的一轮补写结果
- 视图编辑：`Compacted` 以摘要代替切点之前的历史，`Pruned` 替换单个工具结果，都只改变回放，不改已录的 Frame
- Provider：只约定形状，实现由宿主提供，输入超出窗口时抛出 `ContextOverflow`
- 工具：`@tool` 把函数定义成工具
- 技能：从目录读取 SKILL.md，目录渲染进系统提示，正文按需加载
- Tape 查看器：导入一盘 Tape，查看它的轨迹
