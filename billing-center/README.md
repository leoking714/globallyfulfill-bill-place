# Globallyfulfill Billing Center

客户账单门户的 MVP 实现，按《客户账单门户 产品与视觉设计方案 v1.1》落地：客户邮箱/密码登录后只能查看和下载自己的账单；运营在后台创建客户、发布/撤回账单并查看访问日志。视觉沿用主站橙色 + 深蓝 + 浅蓝灰的品牌语气。

## 技术栈

- FastAPI + Jinja2 服务端渲染（无前端构建）
- PostgreSQL 16（psycopg 3 + 连接池）；本地用 `docker-compose.yml` 启动
- Argon2id 密码哈希；服务端会话 + HttpOnly / SameSite=Lax Cookie；CSRF 双重提交
- 账单 PDF 存放在 Web 根目录之外的私有目录，只通过鉴权路由读取

## 目录结构

```
app/
  main.py         客户侧路由：登录、账单中心、详情、PDF 流、错误页
  admin.py        运营后台：登录、发布/撤回、客户与账号、日志
  auth.py         会话、CSRF、登录限流、审计与下载日志
  storage.py      PDF 校验、原子写入、路径穿越防护
  db.py           PostgreSQL 连接池与 schema
  init_db.py      初始化脚本（可选用 --demo 生成演示数据）
  templates/      Jinja2 模板（客户英文界面、后台英文界面）
  static/         样式、交互脚本与官方 Logo
storage/          私有账单文件目录（gitignored，不可被 Nginx alias）
docker-compose.yml 本地 PostgreSQL 16
```

## 本地启动

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

docker compose up -d            # PostgreSQL 16，监听 127.0.0.1:55432
cp .env.example .env            # 修改 SECRET_KEY，本地保持 SESSION_COOKIE_SECURE=0

# 建表并创建管理员（不传密码时自动生成并打印一次）
.venv/bin/python -m app.init_db --admin-email admin@globallyfulfill.com

# 可选：写入演示客户与账单，用于本地预览视觉
.venv/bin/python -m app.init_db --admin-email admin@globallyfulfill.com --demo

.venv/bin/uvicorn app.main:app --reload --port 8000
```

数据库连接默认 `postgresql://billing:billing_local_password@127.0.0.1:55432/billing_center`，
可用 `DATABASE_URL` 指向自建实例。数据持久化在 Docker volume `billing-center_billing_pgdata`。

- 客户登录：http://127.0.0.1:8000/login
- 运营后台：http://127.0.0.1:8000/admin/login（客户登录页不链接后台）
- 健康检查：http://127.0.0.1:8000/healthz

### 演示数据账号（仅在 `--demo` 时创建）

| 客户 | Customer No. | 登录邮箱 | 密码 |
| --- | --- | --- | --- |
| Globally Fulfill Apparel Inc. | 61287 | finance@globally-fulfill.example | DemoPass123 |
| Northline Supply Co. | 60103 | ap@northline.example | DemoPass123 |
| Daxuen Trading Ltd. | DAXUEN | finance@daxuen.example | DemoPass123 |

管理员账号使用初始化命令里的 `--admin-email` 与密码；忘记密码时执行
`python -m app.init_db --admin-email <email> --admin-password '<new>' --reset-admin`。

## 测试

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest tests -q
```

测试会自动创建 `billing_center_test` 数据库并在其中重建表结构，不会碰 `billing_center`。
覆盖未登录跳转、跨客户 404、Void 后不可见、私有文件不可静态访问、CSRF、登录限流、
账号停用、文件校验、版本冲突与下载日志等 14 条权限/安全用例。

## 路由与权限

| 路径 | 用途 | 访问 |
| --- | --- | --- |
| `/login`、`/logout` | 客户登录 / 退出 | 公开 / 已登录 |
| `/billing` | 账单列表、统计、按年筛选、分页 | 客户本人 |
| `/billing/{id}` | 账单摘要 + 明细 + PDF 标签页 | 客户本人 / 管理员 |
| `/billing/{id}/file?disposition=inline\|attachment` | PDF 流，写预览/下载日志 | 服务端鉴权后 |
| `/admin/login` | 运营登录 | 公开 |
| `/admin/bills` | 账单管理、发布抽屉、撤回 | 管理员 |
| `/admin/customers` | 创建客户、创建账号、重置密码、启停 | 管理员 |
| `/admin/audit` | 下载日志与审计轨迹 | 管理员 |

越权、已 Void、不存在的账单统一返回 404，避免泄露账单是否存在。管理员访问 `/billing` 列表会跳到后台。

## 关键规则

- 金额以整数分存储（`amount_minor`），展示为 `USD 4,030.49`；明细行合计必须等于账单金额，否则拒绝发布。
- 同一客户 + 同一账期的版本号唯一且递增；重出账单生成新版本，旧文件不覆盖。
- 上传限制：仅 PDF、`%PDF` 文件头、≤20 MB；UUID 文件名，按 `customers/<customer_no>/<uuid>.pdf` 存放。
- 撤回（Void）为软下架，必须填写原因并二次确认；客户列表、详情、文件立即 404，后台与审计仍可查。
- 会话空闲 8 小时过期（`SESSION_TTL_HOURS`），登录成功后轮换 session id；停用账号或重置密码会吊销该用户全部会话。
- 登录失败统一提示，同一 email + IP 15 分钟内最多 5 次失败，超出返回 429。

## 生产部署要点

1.  `.env` 中设置强随机 `SECRET_KEY`、`SESSION_COOKIE_SECURE=1`，把 `DATABASE_URL` 指向生产 PostgreSQL（不要使用 compose 里的默认密码），`BILL_STORAGE_ROOT` 指向持久化磁盘。
2.  Nginx 终止 TLS 并强制 HTTPS/HSTS；只反代应用到 `/`，**不要** alias 或静态映射 `storage/`。
3.  应用以非 root 用户运行；账单目录仅该用户可读写。
4.  备份：每日 `pg_dump` + 账单目录同步/对象存储复制，备份加密；每季度做一次恢复演练并核对 `file_sha256`。
5.  日志与审计建议保留 180–365 天；`/healthz` 用于探活，不返回版本或路径信息。

## 验收对照（方案第 11 节）

- A1 登录 / A2 会话退出 / A3 客户隔离 / A4 运营发布撤回 / A5 版本 / A6 文件校验 / A7 私有文件 / A8 下载记录：已实现，越权与文件校验路径可用上面的路由手工复核。
- V1 桌面视觉 / V2 移动端（≤767px 表格转卡片、无横向滚动）：已按断点实现。
- S1 Cookie 属性、CSRF、登录限流：已实现。
- S2 备份恢复：部署时按上节流程执行。

## 待确认（方案第 12 节）

1.  正式域名与部署位置（默认 `billing.globallyfulfill.com`）。
2.  是否需要在客户界面增加中文切换（当前仅英文）。
3.  Logo：已使用 `app/static/img/globallyfulfill-logo.webp` 原图（含 slogan），页头 42px、登录页 66px、后台 38px，移动端缩至 38px；favicon 由 G 标记裁切生成。
4.  后台界面语言：当前与方案 4.4 的界面文案一致使用英文；若运营需要全中文，可直接替换 `templates/admin/` 与 `web.py` 中的提示文案。
5.  客户是否允许展开查看旧版本（当前仅后台可查）。
6.  账单样例 PDF 与首期客户名单（当前演示数据均为虚构）。
