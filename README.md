

<!-- altare auto-deploy test 2026-12-25 -->
# Globallyfulfill 客户账单门户

当前进度快照：2026-12-24。

## 目录

- [`billing-center/`](billing-center/)：可运行的客户账单门户（FastAPI + Jinja2 + PostgreSQL），含代码、模板、静态资源和测试。
- [`交付文档/`](交付文档/)：最新实现版设计文档 v1.3 与 2026-12-24 任务进度报告（docx + pdf）；旧版 v1.0–v1.2 已清理。
- [`billing-center/REVIEW_FIXES_2026-12-24.md`](billing-center/REVIEW_FIXES_2026-12-24.md)：下一轮开发待修问题与验收标准。
- [`billing-center/UPLOAD_PARSE_SPEC_2026-12-24.md`](billing-center/UPLOAD_PARSE_SPEC_2026-12-24.md)：早期上传自动预填规格，仅作历史记录；本阶段不实施自动解析或 n8n 直传。

## 当前状态

- MVP 已实现客户登录、账单查看/下载、运营后台发布/撤回、客户与账号管理、多角色权限、中英双语、下载/审计日志。
- 已提供权限、安全与关键展示逻辑的自动化测试；每条用例使用独立重建的测试数据，不依赖历史序列或执行顺序。
- 评审发现的时间显示、账单数口径、文案/README、管理员预览标识及测试隔离问题已修复，原始评审记录保留在 `REVIEW_FIXES_2026-12-24.md`。
- 当前上传支持 PDF/XLSX 原文件；PDF 内嵌预览，XLSX 提供有界只读 HTML 预览和原文件下载。金额、币种、日期、标题可空，本阶段不做自动解析、金额明细校验、AI 或 n8n 直传。

## 本地运行

见 [`billing-center/README.md`](billing-center/README.md)。

## 未入库内容

`.env`、`.venv/`、`billing-center/storage/`（私有 PDF）、缓存与 `.DS_Store` 不入库。
