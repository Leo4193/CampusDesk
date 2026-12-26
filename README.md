# CampusDesk · 学生组织办公与管理系统

一个自托管的校园学生组织内部办公系统：证明申请、活动报销、部门例会纪要、部门云盘、工作日历、
人员信息与内部账号。纯 Python 标准库 HTTP 服务 + SQLite，无需前端构建。

> 这是**公开的脱敏示例版**：组织名称、校徽/印章/证明底图、真实姓名与学号、
> 联系方式、生产地址和网关凭据均已移除或替换为示例值；随包的底图为重新生成的
> 空白占位模板（`assets/`），并**不包含**原始内部文档与运维快照。

## 主要功能

### 游客（不登录）

- **请假证明申请**：学校邮箱验证码 → 填写课程、节次、事由 → 生成凭证号 → 查询下载 PDF。
- **志愿服务证明**：验证邮箱后填写服务日期与活动名称（中英文）→ 提交 → 超级管理员审批 → 下载 A4 PDF。
- **凭证查询**：用学校邮箱验证码查看进度、下载已通过的 PDF。

### 登录用户

- **账号体系**：邮箱 + 密码登录，首次登录需验证码并设置密码；密码 60 天强制更换。
- **工作证明**：按任职经历（最多 6 段）自动排版成 A4 双页 PDF。
- **活动报销**：活动 → 单项（订单截图 / 支付记录 / 发票 PDF）→ 部门级审批 → 委员会级审批 →
  归档 → 导出 zip（决算表 xlsx + A4 材料汇编 + 策划案等附件）。
- **人事清查**：每轮重新填写问卷，超级管理员审批后自动建号或更新账号；开放注册（`/register`）提交后
  显示「已提交」页，通过与不通过均发邮件，再次验证邮箱按状态进入「已提交」/「你已拥有内部账号」/重填表单。
- **部门例会纪要**：管理员发布一期工作 → 各部门管理员上传本部门 Word 纪要 → 汇总查看、打包下载。
- **部门云盘**：每个部门一个主文件夹，支持多层文件夹、上传文件/整个文件夹、重命名、
  拖动归类、预览与下载（单个或批量打包）；按部门限制容量。
- **工作日历**：按学期 18 周的甘特图，支持多部门协作、子工作、通知与云盘文件关联。

### 角色

`member`（工作人员）< `head`（部门负责人）< `presidium`（超级管理员）< `root`（系统管理员）。
权限集中在 `app/accounts.py` 的 `PERMISSIONS` 表里判定。

## 环境要求

- Python **3.12+**（代码使用了该版本的 f-string 语法）
- 依赖见 `requirements.txt`：Pillow（渲染）、pypdf（PDF 嵌入）、openpyxl（xlsx）、pypinyin（姓名转英文）
- 中文字体：字体文件因授权原因不随仓库分发。可安装 `fonts-noto-cjk`，并设置 `APP_FONT`，
  例如 `APP_FONT=/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc`；详见 `assets/fonts/README.md`。
- 可选：LibreOffice（用于 Office 文件的在线预览）

## 快速开始

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env.local          # 填入 APP_KEY（随机 64 位 hex）
python tools/dev.py                  # 加载 .env.local 并启动 http://127.0.0.1:8080
```

一键 DEMO（自动造演示数据 + 起服务 + 打开浏览器）：

```bash
python tools/local_test.py            # 数据写入 .local-data/，不会碰 ./data
python tools/local_test.py --fresh    # 清空本地演示数据后重来
python tools/local_test.py --no-open  # 不自动打开浏览器
```

`MAIL_MODE=dev` 时验证码不会真正发邮件，写入 `<DATA_DIR>/dev_mail.log`。

生成演示数据 / 管理员：

```bash
DATA_DIR=./data python -m app.demo
DATA_DIR=./data python -m app.admin_cli list
DATA_DIR=./data python -m app.admin_cli add <学号> \
  --name '姓名' --email <学号>@example.edu.cn --role member
```

## 架构

```
浏览器 ──HTTPS──> Nginx ──HTTP 127.0.0.1:8080──> app.server（单进程 ThreadingHTTPServer）
                     │                              ├─ SQLite  data/app.db
                     ├─ 静态 /static/*              ├─ PDF     data/pdf/
                     ├─ 限速 /api/*                 ├─ 附件    data/files/
                     └─ /health                     └─ 邮件    SMTP / 腾讯云 SES
```

- 单进程 `ThreadingHTTPServer`（`app/server.py`），无 Web 框架、无前端构建、页面服务端渲染。
- 功能模块以路由钩子挂载：`web_v2` / `web_certs` / `web_census` / `web_expenses` / `web_drive` /
  `web_workcal` / `web_minutes` / `web_projects` / `web_review` / `web_stats`；
  每个模块暴露 `handle(handler, path, method)`。
- PDF 由 Pillow 叠字 + 手写 PDF 写出器生成；发票 PDF 用 pypdf 矢量嵌入。
- Office 在线预览用 LibreOffice headless 转 PDF，并按文件缓存。
- 登录会话使用签名 Cookie；邮箱验证码只有 HMAC 摘要落库；发信内容只在 dev 日志或 SMTP/SES 中。

### 目录

```
app/
  server.py       HTTP 入口与路由挂载
  web_v2.py       登录、会话、个人信息、工作台
  web_certs.py    证明的申请页 / 审批台 / 下载
  web_census.py   人事清查问卷、注册与审批
  web_expenses.py 活动、报销项、审批、归档、导出入口
  web_minutes.py  部门例会纪要
  web_drive.py    部门云盘
  web_workcal.py  工作日历
  accounts.py     账号、角色权限表、密码策略、审计
  certificates.py 证明校验 / 编号 / PDF / 审批
  census.py       轮次、问卷校验、审核建号
  expenses.py     活动 / 单项 / 审批 / 归档 / 汇总
  minutes.py      例会纪要；richtext.py 富文本清洗
  exports.py      决算表 xlsx、材料汇编、zip
  uploads.py      multipart 解析与附件存储
  preview.py      Office → PDF 预览与缓存
  cert_layouts.py / sheet.py / render.py / pdfgen.py  版式与 PDF 渲染
  service.py / codes.py / db.py / mailer.py / session.py / auth.py / seal.py
  config.py       学院、部门、任职、校区、类别与限制
assets/           脱敏占位底图、图标、模板（xlsx/docx）；不含字体
deploy/           install.sh、systemd、nginx、备份 / 冻结脚本（示例值，需按环境修改）
tests/            标准库 unittest：单元 + 端到端 HTTP 测试
tools/            本地启动、演示数据、页面冒烟与 JS 校验
```

## 测试

```bash
python -m unittest discover -s tests -t .    # 242 项
python tools/smoke_pages.py                   # 起临时服务检查关键页面
python tools/check_pages_js.py <node路径>     # 检查页面内联 JS 语法（需要 Node）
```

## 部署

`deploy/install.sh` 是幂等的：同步代码 → 准备 `/etc/campusdesk.env`（已存在则沿用）→
字体检查 → systemd → Nginx → 运维脚本 → 每日备份 cron。
部署前请按实际域名、用户、路径、邮箱服务与密钥修改 `deploy/` 下的示例配置。

## 环境变量

| 变量                                  | 说明                                                    |
| ----------------------------------- | ----------------------------------------------------- |
| `APP_KEY`                           | 64 位 hex。凭证号置换、Cookie 签名、邮箱 HMAC/加密的根密钥。更换后已发凭证号将全部失效 |
| `DATA_DIR`                          | 数据目录，含 `app.db`、`pdf/`、`dev_mail.log`                 |
| `BASE_IMAGE` / `APP_FONT`           | 请假单底图、中文字体路径                                          |
| `PORT`                              | 应用监听端口，默认 8080（仅 127.0.0.1）                           |
| `PUBLIC_BASE_URL`                   | 邮件里链接用的对外地址                                           |
| `MAIL_MODE`                         | `dev` / `smtp` / `ses`                                |
| `SMTP_*`、`SES_*`、`TENCENT_SECRET_*` | 邮件服务配置                                                |
| `ADMIN_INITIAL_PASSWORD`            | 新账号初始口令（默认 `ChangeMe2026!`，首次登录强制修改）                  |

## 已知取舍

- 单进程 HTTP 服务 + SQLite，适合几十到几百人的学生组织内部使用。
- 审批按组织当前流程设计。
- 随包的 `assets/certificates/*.png`、`assets/base.jpg` 是重新生成的占位模板，无校名校徽；
  正式使用前请替换为自己有授权的版本，并相应调整 `app/cert_layouts.py` 与 `app/render.py` 的坐标。
- 原项目的内部运维 / 需求文档、线上快照、真实数据与部分专用工具未包含在此公开版中。

## License

MIT，见 [LICENSE](LICENSE)。
