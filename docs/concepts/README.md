# 概念

这部分面向所有正在评估 TapeHead 渴望了解它或对其充满好奇的人，内容侧重于宏观概览以及 TapeHead 所解决的问题和设计哲学，并阐述了为何无论从外部还是内部来看，它都与典型的 Agent Framework 截然不同，是更加面向企业和 Harness Designer 的。

- [Tape](./tape.md) 一盘沿着时间箭头记录真实历史磁带，是唯一的事实来源，让 Agent 历史上的任意时刻都能被精确重建
- [Silo](./silo.md) 存放 Tape 的带库，Tape 经它出入库，名字是一盘 Tape 在库里唯一的身份
- [Medium](./medium.md) 带库建在其上的介质，只承载不理解，换一种介质不改变规则，也不改变格式
- [Core](./core.md) 只守住 Tape 的内核，它不是 agent：机制在内，策略在外，模型所见皆在带上
