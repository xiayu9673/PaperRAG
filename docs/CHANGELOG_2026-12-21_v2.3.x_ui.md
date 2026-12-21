# 个人rag知识库 v2.3.x · 界面一致性、全站下拉控件与文案精修（开发日志）

2026 年 12 月 21 日 · v2.3.1 正式发布后的界面状态显示与全站控件一致性精修（本地开发中，尚未对外发布，沿用 v2.3.1 程序版本号）。[上一开发日志（性能优化）](CHANGELOG_2026-12-21_v2.3.x_perf.md) · [上一正式版 v2.3.1](CHANGELOG_2026-12-21_v2.3.1.md) · [使用指南](../USAGE.md)

## 一、新功能与核心能力升级

- **新增「无需清洗」前端筛选选项**　在一手资料列表的清洗状态筛选下拉框中新增「无需清洗」项，方便单独查看「政策与档案」及田野笔记、会议纪要等不参与访谈清洗流程的资料。本次仅调整前端筛选与展示，未新增或改动后端清洗状态枚举与索引结构。

## 二、界面与交互精简

- **「政策与档案」清洗状态改显「无需清洗」**　一手资料列表中的「政策与档案」及其下级目录资料（无论导入时是否标注了 `material_kind`），「清洗状态」列统一由绿色「已核验」调整为中性灰 **「无需清洗」**，与田野笔记、会议纪要等非访谈材料保持一致，避免扫描件同时出现红色 `⚠ 扫描件` 与绿色「已核验」造成的理解混淆。
- **筛选口径与列表展示对齐**　在列表中按「已核验」「原始未洗」「待校对」「已校对」筛选时，不再混入显示为「无需清洗」的政策与档案资料；选择「无需清洗」即可集中查看此类资料。
- **全站单行下拉框（`<select>`）外观与等高统一**　在 `styles.css` 落地全局 `select:not([multiple]):not([size])` 统一规则（`-webkit-appearance: none; appearance: none;` + 自定义单向下箭头），并将 `styles.css`、`evidence.css`、`consistency.css`、`curation.css`、`findings.css`、`privacy.css`、`review.css`、`review_eval.css` 中覆盖下拉箭头的 `background:` 简写统一为 `background-color:`；锁定文献表工具栏 `.table-toolbar` 与弹窗表单 `.modal-form` 输入框及下拉框精确等高 `34px`，彻底消除 macOS 原生应用里「全部清洗状态」「上级编码」「归入问题或论点」等下拉框矮一截的问题。
- **导入位置栏留白与 8 处过长占位文案精简**　为 `#primary-upload-target` 补充 `margin-bottom: 10px` 与 `gap: 8px`，拉开「文件导入位置」与下方虚线导入框的距离；精简文献表筛选框（`筛选标题、作者、标签…`）、快速记缺口框、双库检索框、全局检索面板 `⌘K`、项目重命名、AI 模型名及千问业务空间等 8 处易被截断的 `placeholder`，完整示例迁入 `title` 悬浮提示。

## 三、稳定性与问题修复

- **保持既有「权威参考」后端合同不变**　底层数据库、检索参数 `clean_status="verified"`、一手资料清洗页「查找依据」中的「已核验 · 政策与档案」权威参考标记及现有 E2E 校验均保持原状，不影响政策档案作为本地依据参与核对。
- **保留文档详情抽屉只读状态一致性说明**　详情抽屉内的 `#ann-clean-status` 仍保持禁用态并显示「已核验」（悬停提示“已核验的权威参考资料，不参与访谈清洗”），以与现有自动化验收契约保持一致；如需同步调整将在后续界面精修中统一处理。
- **补充前端回归测试**　在 `tests/test_opt_frontend.py` 新增 `test_policy_archives_display_and_filter_as_no_clean`，验证政策与档案（含空 `material_kind` 与 `policy`）、非访谈材料、已核验访谈稿的徽章渲染及筛选结果。

## 四、快速验收清单

- [x] **前端与静态审计回归**：`node --check`（`app.js` / `review.js` / `transcription.js`）、`audit_ui_css.py` 全量 17 份 CSS 静态审计全绿；运行 `test_opt_frontend.py`、`test_p1_frontend_and_ext.py`、`test_p2_frontend_and_ext.py`、`test_transcription.py`、`test_p2_ops_and_docs.py`、`test_release_copy.py` 全部通过。
- [x] **浏览器多视口实机核验**：在 `1440×900`、`1200×820`、`940×820` 实测确认 `#primary-upload-target` 距虚线框 `10px`、`.table-toolbar` 与 `.modal-form` 全排严格等高 `34px`、搜索与筛选框零占位截断。
- [x] **权威参考回归**：运行 `.venv/bin/pytest -q tests/test_review_jobs.py -k test_project_archives_are_evidence_not_transcripts` → 1 项通过。
- [x] **改动范围核验**：确认 `src/paper_rag/web/index.html` 仅在列表筛选下拉 `#filter-clean-status` 新增「无需清洗」，未误改详情抽屉 `#ann-clean-status`。
- [x] **文案与文档核对（原则 11）**：本次仅调整列表徽章文案与新增前端筛选项，不影响清洗页依据核验与底层行为；随下一补丁版发版时再统一同步用户手册与发布说明。

## 五、待后续更新内容（Roadmap）

沿用 [v2.3.x 性能开发日志](CHANGELOG_2026-12-21_v2.3.x_perf.md) 的规划项，并补充本次后续跟进：

- **随下个补丁版（如 v2.3.2）统一发版**：合并 Apple Silicon 性能优化与 Windows 10/11 实机复测结果后，统一更新版本号并构建 macOS / Windows 四套安装包。
- **验证老用户升级覆盖 LaunchAgent 流程**：确认通过新版安装脚本升级的 macOS 老用户会自动将既有 `Background` plist 平滑覆盖为 `Interactive`。
- **视实机体验决定抽屉状态文案**：确认详情抽屉内的政策档案状态是否也从禁用的「已核验」调整为「无需清洗」并同步更新 E2E 断言。
