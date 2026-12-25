# Globallyfulfill Billing Center

客户账单门户的 MVP 实现，按《客户账单门户 产品与视觉设计方案 v1.1》落地：客户邮箱/密码登录后只能查看和下载自己的账单；运营在后台创建客户、发布/撤回账单并查看访问日志。视觉沿用主站橙色 + 深蓝 + 浅蓝灰的品牌语气。

## 技术栈

- FastAPI + Jinja2 服务端渲染（无前端构建）
- PostgreSQL 16（psycopg 3 + 连接池）；本地用 `docker-compose.yml` 启动
- Argon2id 密码哈希；服务端会话 + HttpOnly / SameSite=Lax Cookie；CSRF 双重提交
- XLSX 预览默认把第一个工作表转为 PDF（横向 A4、按一页宽缩放、水平居中，居中对齐的长文本列自动加宽），由项目内置的 PDF.js 阅读器按容器宽度居中显示，支持缩放；图片随 PDF 一起呈现。PDF 首次打开时生成并缓存为 `<原文件>.preview.pdf`，删除账单时一并清理
- 转换需要 LibreOffice（`LIBREOFFICE_PATH` 或系统默认路径）；未安装时自动改用表格视图。`?view=sheet` 为 Univer 只读电子表格视图，`?fallback=1` 为基础 HTML 表格
- 渲染组件（Univer、PDF.js）随应用放在 `app/static/vendor/`，不从外部 CDN 加载
- 账单 PDF/XLSX 存放在 Web 根目录之外的私有目录，只通过鉴权路由读取

## 目录结构

```
app/
  main.py         客户侧路由：登录、账单中心、详情、PDF 流、错误页
  admin.py        运营后台：登录、发布/撤回、客户与账号、日志
  auth.py         会话、CSRF、登录限流、审计与下载日志
  storage.py      PDF/XLSX 真实类型与大小校验、原子写入、路径穿越防护
  spreadsheet.py  XLSX 第一个工作表转 Univer 快照（公式不执行），以及基础 HTML 表格回退预览
  db.py           PostgreSQL 连接池与 schema
  init_db.py      初始化脚本（可选用 --demo 生成演示数据）
  templates/      Jinja2 模板（客户与后台均支持中英双语）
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

测试会自动创建 `billing_center_test` 数据库，并在每条用例前独立重建表结构、序列和种子数据，不会碰 `billing_center`。
覆盖未登录跳转、跨客户 404、Void 后不可见、私有文件不可静态访问、CSRF、登录限流、
账号停用、真实文件类型校验、自动版本、可选金额、PDF/XLSX 预览与下载、权限隔离、下载日志，以及时区和管理员预览标识等回归用例。

## 路由与权限

| 路径 | 用途 | 访问 |
| --- | --- | --- |
| `/login`、`/logout` | 客户登录 / 退出 | 公开 / 已登录 |
| `/billing` | 账单列表、统计、按年筛选、分页 | 客户本人 |
| `/billing/{id}` | 账单摘要 + 明细 + PDF 标签页 | 客户本人 / 管理员 |
| `/billing/{id}/file?disposition=inline\|attachment` | PDF 预览或原文件下载，写预览/下载日志 | 服务端鉴权后 |
| `/billing/{id}/preview` | XLSX 第一个工作表的 PDF 预览（居中、适应宽度；`?view=sheet` 表格视图，`?fallback=1` HTML 表格），写预览日志 | 服务端鉴权后 |
| `/billing/{id}/preview.pdf` | XLSX 转换后的 PDF 文件，供阅读器读取 | 服务端鉴权后 |
| `/admin/login` | 运营登录 | 公开 |
| `/admin/bills` | 账单管理、发布抽屉、撤回 | 管理员 |
| `/admin/customers` | 创建客户/账号、搜索筛选、重置密码、软删除 | 管理员与运营（删除仅终极管理员） |
| `/admin/audit` | 下载日志与审计轨迹；运营仅看本人及所负责客户 | 管理员与运营 |

越权、已 Void、不存在的账单统一返回 404，避免泄露账单是否存在。管理员访问 `/billing` 列表会跳到后台。

## 关键规则

- 金额以整数分存储（`amount_minor`）；新上传的金额、币种、账单日期和展示标题均可选，金额为空显示 `—`，不参与统计；币种单选 CNY/USD/EUR。
- 新上传仅要求客户、账期和原文件，不采集逐行明细；历史明细字段与已有记录保留，账单日期为空时使用上传当天。
- 同一客户 + 同一账期的版本号唯一且自动递增；重出账单生成新版本，旧文件不覆盖。
- 上传支持 PDF/XLSX、真实文件结构校验、≤20 MB；UUID 文件名，按 `customers/<customer_no>/<uuid>.<ext>` 私有存放。XLSX 另限制解压后大小。
- 账单列表按账期开始/结束日期筛选，采用区间重叠匹配；长文件名单行省略并通过 title 保留完整名称。
- 客户、账号和运营账号页面默认显示列表，通过创建按钮打开带动画的表单弹窗；创建客户后直接打开新建账号弹窗并自动选中该客户。账单与访问日志页面保留各自的功能切换。
- 撤回（Void）为软下架，必须填写原因并二次确认；客户列表、详情、文件立即 404，后台与审计仍可查。
- 客户、客户账号与运营账号的删除均为永久删除：清除账号、关联账单与私有文件、登录/访问/审计记录；运营账号还会删除其上传的账单。停用则保留全部信息。应用启动时会清理旧版软删除遗留记录，释放原客户编号和账号名。
- 所有永久删除均显示高危确认，确定按钮需等待 3 秒后才可点击；作废账单删除会同步移除该账单的审计记录。
- 登录账号可为普通账号或邮箱格式；创建时可选择默认 `@globallyfulfill.com` 后缀或不使用后缀，已有账号不受影响。
- 会话空闲 8 小时过期（`SESSION_TTL_HOURS`），登录成功后轮换 session id；停用账号或重置密码会吊销该用户全部会话。
- 登录失败统一提示，同一账号 + IP 15 分钟内最多 5 次失败，超出返回 429。

## 生产部署要点

1.  `.env` 中设置 `APP_ENV=production`、强随机 `SECRET_KEY`、`SESSION_COOKIE_SECURE=1`，把 `DATABASE_URL` 指向生产 PostgreSQL（不要使用 compose 里的默认密码），`BILL_STORAGE_ROOT` 指向持久化磁盘。生产环境会因弱默认密钥或非 Secure Cookie 拒绝启动。
2.  Nginx 终止 TLS 并强制 HTTPS/HSTS；只反代应用到 `/`，覆盖 `X-Forwarded-For`，并确保应用端口不能被绕过直接访问。`TRUSTED_PROXY_IPS` 只填写实际代理的对端 IP；**不要** alias 或静态映射 `storage/`。
3.  应用以非 root 用户运行；账单目录仅该用户可读写。
4.  备份：每日 `pg_dump` + 账单目录同步/对象存储复制，备份加密；每季度做一次恢复演练并核对 `file_sha256`。
5.  日志与审计建议保留 180–365 天；`/healthz` 用于探活，不返回版本或路径信息。

### 容器部署

仓库根目录的 `Dockerfile` 基于 `python:3.13-slim`，安装项目依赖和 `libreoffice-calc`（用于 XLSX 转 PDF 预览）及 Noto CJK 字体，以非 root 用户运行，监听 `$PORT`（默认 8000），账单文件存放在 `/data/bills`。

```bash
# 在仓库根目录执行
docker build -t billing-center .
docker run -d -p 8000:8000 --env-file billing-center/.env -v billing-bills:/data/bills billing-center
curl -i http://127.0.0.1:8000/healthz
```

- `.env` 的写法与直接运行时相同；`BILL_STORAGE_ROOT` 已由镜像固定为 `/data/bills`，请把该目录挂载为数据卷，否则重新部署后账单文件会丢失。
- 直接在 Linux 服务器运行（不用容器）时，改为安装 `libreoffice-calc` 和中文字体（Debian/Ubuntu：`fonts-noto-cjk`），应用会自动在常见路径查找 `soffice`，也可用 `LIBREOFFICE_PATH` 指定。
- 未安装 LibreOffice 时，Excel 预览会自动退回为表格视图，不影响上传和下载。

## 验收对照（方案第 11 节）

- A1 登录 / A2 会话退出 / A3 客户隔离 / A4 运营发布撤回 / A5 版本 / A6 文件校验 / A7 私有文件 / A8 下载记录：已实现，越权与文件校验路径可用上面的路由手工复核。
- V1 桌面视觉 / V2 移动端（≤767px 表格转卡片、无横向滚动）：已按断点实现。
- S1 Cookie 属性、CSRF、登录限流：已实现。
- S2 备份恢复：部署时按上节流程执行。

## 待确认（方案第 12 节）

1.  正式域名与部署位置（默认 `billing.globallyfulfill.com`）。
2.  是否需要在客户界面增加中文切换（当前仅英文）。
3.  Logo：已使用 `app/static/img/globallyfulfill-logo.webp` 原图（含 slogan），客户页头 64px、登录页 66px、后台 56px；小屏客户页 46px、后台 44px，左右与页面内容/菜单保持相同内边距；favicon 由 G 标记裁切生成。
4.  后台界面语言：当前与方案 4.4 的界面文案一致使用英文；若运营需要全中文，可直接替换 `templates/admin/` 与 `web.py` 中的提示文案。
5.  客户是否允许展开查看旧版本（当前仅后台可查）。
6.  账单样例 PDF 与首期客户名单（当前演示数据均为虚构）。
