"""领域枚举与常量。"""

from __future__ import annotations

CATEGORIES = ("物流配送", "商品质量", "退换货", "价格优惠", "发票", "其他")

PRIORITIES = ("高", "中", "低")

ACTIONS = (
    "退款",
    "退货",
    "换货",
    "补发",
    "维修",
    "开票",
    "退货退款",
    "咨询",
    "其他",
    "无法判断",
)

STATUS_PENDING = "待审核"
STATUS_APPROVED = "已确认"
STATUS_EDITED = "已修改"
STATUS_REJECTED = "已退回"
REVIEW_STATUSES = (STATUS_PENDING, STATUS_APPROVED, STATUS_EDITED, STATUS_REJECTED)
APPROVED_STATUSES = (STATUS_APPROVED, STATUS_EDITED)

DECISION_APPROVE = "approve"
DECISION_REJECT = "reject"
DECISIONS = (DECISION_APPROVE, DECISION_REJECT)

# 人工审核时允许修改的分析字段。
EDITABLE_FIELDS = (
    "category",
    "priority",
    "order_id",
    "product",
    "issue_summary",
    "requested_action",
    "reply_draft",
)

# 提示词版本名与文件名前缀一致。升级提示词时新增文件并改这里。
DEFAULT_PROMPT_VERSIONS = {
    "analyze": "analyze_v1",
    "reply": "reply_v1",
}

# 模型输出字段限制（防止异常长文本撑爆审核台 / Excel）。
MAX_FIELD_LENGTHS = {
    "order_id": 80,
    "product": 100,
    "issue_summary": 240,
    "reply_draft": 600,
}

# 低置信度阈值（人工审核台仍会展示，所有工单都必须人工确认）。
LOW_CONFIDENCE_THRESHOLD = 0.6

# 分类的常见口语别名 -> 标准分类，用于容错模型输出。
CATEGORY_ALIASES = {
    "物流": "物流配送",
    "物流配送": "物流配送",
    "配送": "物流配送",
    "快递": "物流配送",
    "质量": "商品质量",
    "商品质量": "商品质量",
    "产品质量": "商品质量",
    "退换": "退换货",
    "退换货": "退换货",
    "退货": "退换货",
    "换货": "退换货",
    "价格": "价格优惠",
    "价格优惠": "价格优惠",
    "优惠": "价格优惠",
    "促销": "价格优惠",
    "发票": "发票",
    "开票": "发票",
    "其他": "其他",
    "其它": "其他",
    "咨询": "其他",
}

PRIORITY_ALIASES = {
    "高": "高",
    "紧急": "高",
    "中": "中",
    "普通": "中",
    "低": "低",
}

ACTION_ALIASES = {
    "退款": "退款",
    "退货": "退货",
    "换货": "换货",
    "补发": "补发",
    "维修": "维修",
    "开票": "开票",
    "退货退款": "退货退款",
    "咨询": "咨询",
    "其他": "其他",
    "无法判断": "无法判断",
    "无": "无法判断",
}
