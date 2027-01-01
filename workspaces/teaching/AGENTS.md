# AGENTS.md · 教学与教研空间 (`teaching`)

本工作空间遵循文件驱动的多智能体协同契约（隔离目录 + Skill 六步 SOP + 任务队列 `list` + 跨轮 `log.md`）：

1. **空间职责**：服务每日教案精制、导学案、错题梯度微测与课后三分钟教学反思。
2. **默认优先席位**：`workbuddy`（主中枢只负责按队列分发，执行与审查分离，不自审自批）。
3. **Skill 六步约定**：先跑通具体任务 → 再打包固化成 `skills/*.md` → 小写短横线（`kebab-case`）语义命名 → 使用反馈迭代 → 纳入 Git 版本控制 → 本文件自动同步入口清单。
4. **任务队列 (`list.json`)**：按序存入多条原子任务，由主中枢统一分发，干完即释放会话上下文。
5. **独立产出 (`outputs/`)**：所有任务报告落盘到本空间 `outputs/`，跨空间隔离防撞车。
6. **持久记忆 (`log.md`)**：每次完成后自动追加 3 行脱敏摘要（完成/结论/风险，单行 ≤60 字）；下一棒仅按需读取最近 4 条。
7. **隐私红线**：所有 Skill 注入、队列任务与 `log.md` 读写均须通过 `p0_core` 二次出境隐私门禁，严禁泄露凭据、个人信息或未脱敏敏感数据。

## 本空间 Skill 清单（自动同步）

| Skill ID（kebab-case） | 用途与标题 | 文件路径 | 调用约定 |
| --- | --- | --- | --- |
| `after-class-reflection` | 课后三分钟教学反思 SOP（Muse 精修版） | `skills/after-class-reflection.md` | 派单栏挂载或队列指定 `skill_id: "after-class-reflection"` |
| `lesson-plan-4page` | 4 页精品教案与教学反思 SOP（Muse 精修版） | `skills/lesson-plan-4page.md` | 派单栏挂载或队列指定 `skill_id: "lesson-plan-4page"` |
| `mistake-micro-quiz` | 错题梯度微测与讲评 SOP（Muse 精修版） | `skills/mistake-micro-quiz.md` | 派单栏挂载或队列指定 `skill_id: "mistake-micro-quiz"` |
