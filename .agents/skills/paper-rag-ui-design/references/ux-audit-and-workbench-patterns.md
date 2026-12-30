# 工作台场景与验证方法

从受影响的一行选取验证方法。使用合成资料，避免真实外发、扣费和破坏性操作。表中的测试可在仓库根目录运行，浏览器用例需要 Playwright 和本机 Chromium。

| 场景 | 如何判断改动有效 | 相关用例 |
|---|---|---|
| 总览、检索与资料列表 | 空库能开始操作，长标题能读全。切项目后只显示当前范围的结果，命中能回到原文。 | `tests/browser_research_e2e.py`、`tests/browser_project_switch_e2e.py` |
| 阅读与笔记 | 用键盘切换目录、详情、翻页和查找。编辑笔记时方向键留给输入框。变更窗口大小后能接续阅读。 | `tests/browser_reader_e2e.py`、`tests/test_opt_frontend.py` |
| 清洗、转写与回听 | 选稿、录音和发言对应。切换筛选时回听不跳到别的记录。校对候选、原稿和人工结论能区分。 | `tests/browser_review_e2e.py`、`tests/browser_transcription_e2e.py` |
| 研究证据与质性分析 | 同一原句可从不同工作位置引用。矩阵计数能回查原句及版本。撤回后不继续显示为有效依据。 | `tests/browser_evidence_e2e.py`、`tests/browser_qualitative_e2e.py` |
| 弹窗、通知与长任务 | 表单能用键盘完成。关闭不误提交，部分失败保留已完成内容，仅重试需要处理的部分。 | `tests/browser_feedback_e2e.py`、`tests/browser_page_ocr_e2e.py` |
| 采集插件 | 目标范围明确。中断后有恢复入口。回看本地快照时不请求外部资源。 | `tests/browser_clipper_e2e.py` |

例如，修改阅读器快捷键后可运行 `python -m tests.browser_reader_e2e`。调整公共布局时，可从 1360×900 逐步缩小，重点检查实际发生折行、遮挡或焦点丢失的尺寸。触及原生滚动条、媒体或窗口行为时，单独记录实际验证的引擎。

审查发现问题时，优先说明用户做了什么、哪里受阻、如何复现。保留能区分新问题和既有问题的证据。字体、间距等实现选择见[色彩与排版](design-tokens-and-craft.md)。
