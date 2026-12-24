# Globallyfulfill 客户账单门户

当前进度快照：2026-12-24。

## 目录

- [`billing-center/`](billing-center/)：可运行的客户账单门户（FastAPI + Jinja2 + PostgreSQL），含代码、模板、静态资源和测试。
- [`交付文档/`](交付文档/)：最新实现版设计文档 v1.3 与 2026-12-24 任务进度报告（docx + pdf）；旧版 v1.0–v1.2 已清理。
- [`billing-center/REVIEW_FIXES_2026-12-24.md`](billing-center/REVIEW_FIXES_2026-12-24.md)：下一轮开发待修问题与验收标准。
- [`billing-center/UPLOAD_PARSE_SPEC_2026-12-24.md`](billing-center/UPLOAD_PARSE_SPEC_2026-12-24.md)：上传账单 PDF 自动预填 V1 规格（仅 pdfplumber 规则解析，不用 AI；暂不做 n8n 直传）。

## 当前状态

- MVP 已实现客户登录、账单查看/下载、运营后台发布/撤回、客户与账号管理、多角色权限、中英双语、下载/审计日志。
- 任务进度报告记录 20 条安全/权限自动化测试；评审发现一个测试隔离问题，详情见 `REVIEW_FIXES_2026-12-24.md` 的 F3。
- 评审发现的问题（时间显示、账单数口径、文案/README、管理员预览标识等）尚未修复，均已列在 `REVIEW_FIXES_2026-12-24.md`。
- 上传 PDF 自动预填目前只有规格，尚未实现。

## 本地运行

见 [`billing-center/README.md`](billing-center/README.md)。

## 未入库内容

`.env`、`.venv/`、`billing-center/storage/`（私有 PDF）、缓存与 `.DS_Store` 不入库。
