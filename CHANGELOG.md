# Changelog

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
