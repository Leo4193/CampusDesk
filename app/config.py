"""静态配置：学院、部门、职位、类别、字段限制、密码策略。"""

from __future__ import annotations

# ---------------------------------------------------------------- 学生基础信息
COLLEGES = [
    "电子与信息工程学院",
    "计算机科学与技术学院（软件学院）",
    "经济与管理学院",
    "外国语学院",
    "数学科学学院",
    "物理科学与工程学院",
    "化学科学与工程学院",
    "机械工程学院",
    "土木工程学院",
    "环境科学与工程学院",
    "建筑与城市规划学院",
    "生命科学与技术学院",
    "材料科学与工程学院",
    "人文学院",
    "法学院",
    "医学院",
    "设计学院",
    "艺术学院",
    "其他学院",
]

POLITICS = ["中共党员", "中共预备党员", "共青团员", "群众"]
GENDERS = ["男", "女"]
GRADES = ["2021级", "2022级", "2023级", "2024级", "2025级", "2026级"]

# ---------------------------------------------------------------- 组织
# 部门：全称与简称必须分别入库（问卷原文要求）
DEPARTMENTS = [
    {"code": "office", "full": "综合事务部", "short": "综合"},
    {"code": "study", "full": "学习发展部", "short": "学习"},
    {"code": "media", "full": "宣传媒体部", "short": "宣传"},
    {"code": "public", "full": "对外联络部", "short": "外联"},
    {"code": "rights", "full": "权益服务部", "short": "权益"},
    {"code": "activity", "full": "活动策划部", "short": "活动"},
]
DEPARTMENT_BY_CODE = {d["code"]: d for d in DEPARTMENTS}
DEPARTMENT_FULL = [d["full"] for d in DEPARTMENTS]
DEPARTMENT_SHORT = [d["short"] for d in DEPARTMENTS]

# 任职（问卷第 9 题）；主席团不在此列，只能由 root 指派
POSITIONS = ["部门负责人（执委）", "组长", "副组长", "志愿者"]
# 仅管理员维护时可选，不开放人事清查填报
POSITION_PRESIDIUM = "主席团成员"
POSITIONS_ADMIN = POSITIONS + [POSITION_PRESIDIUM]
POSITION_EXECUTIVE = "部门负责人（执委）"

# 任职经历（工作证明）里的校区
CAMPUSES = ["东校区", "主校区"]

# ---------------------------------------------------------------- 角色
ROLE_MEMBER = "member"          # 部门工作人员
ROLE_HEAD = "head"              # 部门负责人
ROLE_PRESIDIUM = "presidium"    # 主席团（超级管理员）
ROLE_ROOT = "root"              # 内置 admin，超越超级管理员

ROLES = [ROLE_MEMBER, ROLE_HEAD, ROLE_PRESIDIUM, ROLE_ROOT]
ROLE_RANK = {ROLE_MEMBER: 1, ROLE_HEAD: 2, ROLE_PRESIDIUM: 3, ROLE_ROOT: 4}
ROLE_LABEL = {
    ROLE_MEMBER: "部门工作人员",
    ROLE_HEAD: "部门负责人",
    ROLE_PRESIDIUM: "主席团",
    ROLE_ROOT: "系统最高管理员",
}

# ---------------------------------------------------------------- 证明
CERT_LEAVE = "leave"            # 请假单（v1 流程，application/item 表）
CERT_VOLUNTEER = "volunteer"    # 志愿服务证明
CERT_WORK = "work"              # 工作证明
CERT_KINDS = [CERT_LEAVE, CERT_VOLUNTEER, CERT_WORK]
CERT_LABEL = {
    CERT_LEAVE: "事假证明",
    CERT_VOLUNTEER: "志愿服务证明",
    CERT_WORK: "工作证明",
}

# 工作证明编号：开具日期(8) + 学号(7) + 顺序号(2)
WORK_NO_DAILY_MAX = 99

# ---------------------------------------------------------------- 报销
# 8 个类别来自决算表「报销清单」；remit=对公汇款，card=转卡
EXPENSE_CATEGORIES = [
    {"key": "stage", "name": "舞台音响灯光", "group": "remit"},
    {"key": "other", "name": "其他", "group": "card"},
    {"key": "prize", "name": "奖品", "group": "card"},
    {"key": "print", "name": "文件资料印刷费", "group": "remit"},
    {"key": "meal", "name": "工作简餐", "group": "remit"},
    {"key": "cloth", "name": "服装费用", "group": "card"},
    {"key": "venue", "name": "会场费用", "group": "card"},
    {"key": "hotel", "name": "住宿费", "group": "card"},
    {"key": "traffic", "name": "交通费", "group": "card"},
]
EXPENSE_CATEGORY_BY_KEY = {c["key"]: c for c in EXPENSE_CATEGORIES}
EXPENSE_CATEGORY_NAMES = [c["name"] for c in EXPENSE_CATEGORIES]

# 决算表「报销清单」里费用类别的行顺序（与官方模板一致）
DECISION_CATEGORY_ORDER = ["服装费用", "工作简餐", "会场费用", "奖品", "交通费",
                           "其他", "文件资料印刷费", "舞台音响灯光", "住宿费"]

ACTIVITY_CODE_SEQ_MAX = 999

# ---------------------------------------------------------------- 安全策略
PASSWORD_MIN_LEN = 10
PASSWORD_MIN_CLASSES = 3        # 大写/小写/数字/特殊符号 至少 3 类
PASSWORD_MAX_AGE_DAYS = 60      # 满 60 天强制更换

# 上传限制
MAX_UPLOAD_MB = 20
MAX_IMAGES_PER_KIND = 9         # 订单截图 / 支付记录 各最多 9 张
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
INVOICE_EXTS = {".pdf"}
DOC_EXTS = {".doc", ".docx", ".pdf"}
WORD_EXTS = {".doc", ".docx"}   # 策划案只收 Word

# 活动附件（三类）：策划案可多份；人员清单/活动通知各一份，重传即替换
ACTIVITY_FILE_KINDS = [("plan", "策划案"), ("roster", "人员清单"), ("notice", "活动通知")]
ACTIVITY_FILE_LABEL = dict(ACTIVITY_FILE_KINDS)
PLAN_EXTS = {".doc", ".docx", ".pdf"}
ROSTER_EXTS = {".doc", ".docx", ".pdf", ".xls", ".xlsx", ".csv"}
NOTICE_EXTS = {".doc", ".docx", ".pdf", ".jpg", ".jpeg", ".png"}

# 报销表单枚举
INVOICE_TYPES = ["电子发票", "普通纸质发票"]
REMIT_METHODS = ["转卡", "汇款"]
YES_NO = ["是", "否"]

# 志愿服务项目（下拉库）
PROJECT_NAME_MAX = 60
PROJECT_NAME_EN_MAX = 120

# 部门例会纪要
MINUTES_TITLE_MIN = 2
MINUTES_TITLE_MAX = 80
MINUTES_WEEK_MIN = 1
MINUTES_WEEK_MAX = 20
MINUTES_NOTE_MAX = 200
MINUTES_HTML_MAX = 200_000      # 富文本原文上限（Word 粘贴常带大段样式）
MINUTES_TEXT_MAX = 30_000       # 去掉标签后的正文字数上限
# v3.21：部门纪要改为上传 Word 文档（模板为 .docx）
MINUTES_FILE_EXTS = {".docx", ".doc"}
# ---------------------------------------------------------------- 既有字段限制
REASON_MAX = 25
ITEMS_MAX = 20
PERIOD_MIN, PERIOD_MAX = 1, 12
NAME_MAX = 20
STUDENT_ID_PATTERN = r"^\d{7}$"
TEACHER_MAX = 20
COURSE_NAME_MAX = 40
COURSE_CODE_MAX = 20

# 任职经历（工作证明）
POSITION_RECORD_MAX = 6         # 需求 N4：最多 6 条，超出不放行
POSITION_TITLE_MAX = 30         # 职位文本长度

# ---------------------------------------------------------------- 部门云盘
# 不限文件格式；按部门限制云盘总容量，避免被大文件占满磁盘
DRIVE_QUOTA_BYTES = 2 * 1024 * 1024 * 1024  # 每个部门 2 GB
DRIVE_NAME_MAX = 60

# ---------------------------------------------------------------- 工作日历
WORK_SEASONS = [("spring", "春季学期"), ("autumn", "秋季学期")]
WORK_PRE_WEEKS = 2              # 预备周
WORK_TEACH_WEEKS = 16           # 正式教学周
WORK_TOTAL_WEEKS = WORK_PRE_WEEKS + WORK_TEACH_WEEKS   # 共 18 行
WORK_TITLE_MAX = 60
WORK_OWNER_MAX = 40
WORK_NOTE_MAX = 300
WORK_NOTICE_MAX = 200

# 主页工作日历：主席团自选展示的工作数量上限
HOME_PIN_MAX = 10
