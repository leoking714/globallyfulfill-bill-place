# 客户账单门户 · 评审问题与修复任务单

日期：2026-12-24  
评审对象：`http://127.0.0.1:8001/admin/bills` 及相邻的 admin 页面  
进度依据：`../交付文档/Globallyfulfill_客户账单门户_任务进度报告_2026-12-24.docx`

## 0. 先确认：客户不能看到作废账单（不是 bug）

管理员在 `/admin/bills` 点「查看」进入的 `/billing/{id}` 页面，是**管理员登录态下的预览**；页面提示「该账单已作废，客户不再可见」。

客户角色走的是另一条判断：`app/web.py` 的 `load_bill()` 对非 admin / operator 用户要求
`bill.customer_id == user.customer_id and bill.status == 'published'`，否则 404。已有测试
`test_void_bill_is_hidden_from_customer_and_admin_can_void` 覆盖这条。

**不要为了“管理员能看”把客户权限放开。修复后请继续保留并重跑该测试。**

## 1. 要修复的问题

### F1（高）所有后台时间显示少 8 小时：UTC 当成北京时间显示

- **现象**：评审时本地时间 14:06 点「查看」，`/admin/audit` 新记录的「时间」显示 `2026-12-24 06:06`；账单列表的「发布时间」显示 `03:02`（实际约 11:02）。
- **范围**：`local_dt` 过滤器的所有使用处——后台账单发布时间、最近登录、下载日志时间、审计轨迹时间；不止访问日志一处。
- **根因**：`app/formatting.py:53-61` 的 `local_datetime()` 直接 `datetime.fromisoformat(value).strftime(...)`；数据库里的时间是 `now_iso()` 写入的 UTC ISO 字符串。
- **修复建议**：无时区信息时按 UTC 解析（`replace(tzinfo=timezone.utc)`），然后 `astimezone(ZoneInfo(config.BUSINESS_TIMEZONE))` 再格式化。沿用 `app/config.py` 的 `BUSINESS_TIMEZONE`（默认 Asia/Shanghai），不要写死 +8。
- **验收**：
  - 单元测试：`local_datetime("2026-12-24T06:06:00+00:00") == "2026-12-24 14:06"`；
  - 跨日用例（UTC 16:00 → 次日北京时间）正确；
  - 后台四个时间显示处（发布时间 / 最近登录 / 下载日志 / 审计轨迹）都用北京时间；
  - 可在表头或页脚明确「时间均为北京时间」。

### F2（中）客户列表「账单数」显示 0，但该客户有 1 张已作废账单

- **现象**：`/admin/customers` 的 61287 行显示「账单数 0」；同一后台的 `/admin/bills` 有 1 条 61287 的已作废账单。
- **根因**：`app/admin.py:663` 和 `app/admin.py:676` 的 `bill_count` 子查询只 `WHERE status='published'`，但表头写的是「账单数」，没有说明是「有效/已发布」。
- **建议修复（二选一，推荐第一种）**：
  1. 表头改成「有效账单」，并新增「已作废」数量；或
  2. 保留「账单数」为全部账单总数，另外显示有效数/作废数。
- **验收**：有 1 张已作废账单时，客户列表不再出现容易误读的「账单数 0」；权限范围（operator scope）两条 SQL 同步改。

### F3（中）测试隔离不稳定：全新测试库首跑 19 passed / 1 failed，重跑才 20 passed

- **复现**：
  1. 在隔离测试库 `billing_center_test` 把 `bill_no_seq` 重置到 1；
  2. 运行 `.venv/bin/python -m pytest tests -q`；
  3. 结果 `19 passed, 1 failed`：`test_publish_creates_version_two_and_rejects_duplicate` 首次发布期望 302，实际 409；序列推进后再跑一次才 `20 passed`。
- **根因**：`tests/test_security.py` 的 `_seed()` 硬编码写入 `bill_no = INV-202612-000001/000002`，没有推进 `bill_no_seq`；`_reset_schema()` 也不重置这个序列。下一次发布调用 `_next_bill_no()` 时 `nextval` 可能返回 1 或 2，与 seed 的账单号撞唯一索引，触发 409。
- **修复建议**：测试重置时同时重置 `bill_no_seq`，并让 seed 的 `bill_no` 与序列对齐（或 seed 通过 `_next_bill_no` 生成）。不要只改测试期望绕过 409。
- **验收**：清空/重建 `billing_center_test`、把序列重置到 1 后，连续跑两遍都是 `20 passed`，不依赖上次运行的残留序列。

### F4（低）同一页面名称不统一 + README 过期

- 侧栏是「下载日志」、页内 H1 是「访问日志」；英文分别是 `Download logs` / `Access logs`（`app/i18n.py:110,235,236,429,554,555`）。建议统一为「访问日志 / Access logs」；「下载记录」作为页内分区标题可保留。
- `README.md:73` 还写「14 条权限/安全用例」，报告与当前实际已是 20 条；README 仍写「模板（客户英文界面、后台英文界面）」，和现在的双语功能不一致。请同步 README。

### F5（低，体验项，可一起修）管理员预览的身份提示

管理员从后台进入 `/billing/{id}` 时，页面仍是客户视角（「保密资料 — 仅您的账户可见」、顶部是客户账户菜单）。客户的确看不到作废账单，但建议加一个明显的「管理员预览」标识，避免运营误以为这是客户看到的页面。**只加视图标识，不要改 `load_bill` 的客户权限校验。**

## 2. 已核对、无需修改的部分

- `/admin/bills`、`/admin/customers`、`/admin/operators`、`/admin/audit` 均能打开，空状态/数据行正常。
- 「+ 发布账单」抽屉能打开：客户、周期、账单日期、版本、金额、币种、内部备注、PDF 上传、账单明细、合计校验提示、底部发布/取消按钮均存在；评审时打开后已取消，未提交。
- 「查看」可打开作废账单，但仅 admin / 有该客户 scope 的 operator 可看；客户仍 404（见第 0 节）。
- 中英切换会保持当前 URL、原地切换；评审后已切回中文。
- 当前实际数据：1 个客户、1 个客户账号、0 个运营账号、1 张已作废账单；这些是测试/演示数据，不是生产数据。
- 本轮只点过「查看」和「发布账单」的取消；「查看」按设计新增了 1 条 admin 的「预览」日志。未提交任何账单、未上传 PDF、未建/停用账号。

## 3. 修复后建议的回测

```bash
cd /Users/zuo/Documents/Trae-CN/temp_20261224_01/billing-center
.venv/bin/python -m pytest tests -q          # 目标 20 passed，且干净测试库首跑也过
```

手工：`http://127.0.0.1:8001/admin/bills` 看发布时间应为北京时间；`/admin/customers` 看「有效账单 / 已作废」口径；`/admin/audit` 看时间；再确认客户访问作废详情仍 404。

## 4. 相关后续功能（不混入本 bug 修复）

- 上传账单自动预填：见 `UPLOAD_PARSE_SPEC_2026-12-24.md`。V1 只用 pdfplumber 做规则解析，不用 AI；不做 n8n 直接上传，手动上传仍是唯一入口。
