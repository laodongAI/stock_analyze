"""可转债风险评估：基于可验证字段的透明规则评分，不构成投资建议。"""
from datetime import date, datetime


def _number(value):
    try:
        if value is None:
            return None
        result = float(value)
        return result if result == result and abs(result) != float("inf") else None
    except (TypeError, ValueError):
        return None


def _date(value):
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def analyze_bond_risk(snapshot: dict, terms: dict, as_of: date | None = None) -> dict:
    """计算可解释的风险分数；缺失字段计入覆盖率，不按安全处理。"""
    snapshot = snapshot or {}
    terms = terms or {}
    today = as_of or date.today()
    factors = []
    missing = []

    def add(name, points, maximum, detail, source, severity=None):
        points = max(0, min(int(points), int(maximum)))
        if severity is None:
            severity = "high" if points >= maximum * 0.7 else (
                "medium" if points >= maximum * 0.35 else "low")
        factors.append({"name": name, "score": points, "max_score": maximum,
                        "severity": severity, "detail": detail, "source": source})

    # 信用资质：评级缺失明确标记未知，不赋予低风险分。
    rating = str(terms.get("rating") or "").strip().upper().replace("级", "")
    if not rating:
        missing.append("信用评级")
    else:
        rating_points = (0 if rating.startswith("AAA") else
                         3 if rating.startswith("AA+") else
                         14 if rating.startswith("AA-") else
                         7 if rating.startswith("AA") else
                         22 if rating.startswith("A+") else
                         30)
        add("信用资质", rating_points, 30, f"主体/债项评级：{rating}", "bond_terms.rating")

    # 债底保护：优先用价格与纯债价值计算；缺失时用数据源底价溢价率。
    price = _number(snapshot.get("price"))
    floor = _number(terms.get("pure_bond_value"))
    floor_premium = _number(terms.get("floor_premium"))
    if price is not None and price > 0 and floor is not None and floor > 0:
        premium_to_floor = (price / floor - 1) * 100
        points = (0 if premium_to_floor <= 5 else
                  5 if premium_to_floor <= 10 else
                  10 if premium_to_floor <= 20 else
                  18 if premium_to_floor <= 35 else 25)
        add("债底保护", points, 25,
            f"现价较纯债价值溢价 {premium_to_floor:.2f}%；溢价越高，债底缓冲越弱",
            "snapshot.price / bond_terms.pure_bond_value")
    elif floor_premium is not None:
        points = 0 if floor_premium <= 5 else 5 if floor_premium <= 10 else (
            10 if floor_premium <= 20 else 18 if floor_premium <= 35 else 25)
        add("债底保护", points, 25,
            f"数据源底价溢价率 {floor_premium:.2f}%；该字段用于替代债底估算",
            "bond_terms.floor_premium")
    else:
        missing.append("纯债价值/底价溢价率")

    # 发行规模：规模偏小的券更容易受到单笔交易冲击；字段单位为亿元。
    issue_scale = _number(terms.get("issue_scale"))
    if issue_scale is not None:
        points = 10 if issue_scale < 2 else 6 if issue_scale < 3 else (
            3 if issue_scale < 5 else 0)
        add("发行规模", points, 10,
            f"档案规模 {issue_scale:.2f} 亿元；小规模券的交易冲击风险通常更高",
            "bond_terms.issue_scale")
    else:
        missing.append("发行规模")

    # 转股溢价：反映转股相对正股的估值缓冲，不等同于信用风险。
    premium = _number(snapshot.get("premium"))
    if premium is None:
        missing.append("转股溢价率")
    else:
        points = (0 if premium <= 10 else 4 if premium <= 20 else
                  8 if premium <= 30 else 14 if premium <= 50 else 20)
        add("转股估值", points, 20,
            f"转股溢价率 {premium:.2f}%；溢价较高时，正股上涨向转债传导可能较弱",
            "bond_comparison.premium")

    # 强赎风险只判断正股价格接近触发价的程度，不推断累计交易日条件是否已满足。
    stock_price = _number(snapshot.get("stock_price"))
    redeem_price = _number(terms.get("redeem_trig_price"))
    if stock_price is not None and stock_price > 0 and redeem_price is not None and redeem_price > 0:
        ratio = stock_price / redeem_price
        points = 18 if ratio >= 1 else 12 if ratio >= 0.95 else 6 if ratio >= 0.90 else 0
        detail = (f"正股现价/强赎触发价 = {ratio:.1%}；仅为价格接近度，"
                  "不代表强赎条件已满足或公告已生效")
        add("强赎价格接近度", points, 18, detail,
            "bond_comparison.stock_price / bond_terms.redeem_trig_price")
    else:
        missing.append("正股价格/强赎触发价")

    # 到期时间：到期临近会压缩时间价值并增加退出/兑付事件敏感度。
    expiry = _date(terms.get("expire_date"))
    if expiry:
        days = (expiry - today).days
        points = 20 if days <= 90 else 14 if days <= 180 else 7 if days <= 365 else 0
        add("到期期限", points, 20,
            f"距离到期 {days} 天" if days >= 0 else f"已超过到期日 {-days} 天，需核实存续/摘牌状态",
            "bond_terms.expire_date",
            "high" if days <= 90 else "medium" if days <= 365 else "low")
    else:
        missing.append("到期日")

    # 成交额以元计；只描述当日流动性代理，不冒充盘口深度或历史流动性。
    amount = _number(snapshot.get("amount"))
    if amount is not None:
        points = 15 if amount < 10_000_000 else 9 if amount < 30_000_000 else (
            4 if amount < 100_000_000 else 0)
        add("当日流动性", points, 15,
            f"当日成交额 {amount / 10000:.0f} 万元；仅作当日成交活跃度代理",
            "bond_comparison.amount")
    else:
        missing.append("当日成交额")

    total = sum(item["score"] for item in factors)
    maximum = sum(item["max_score"] for item in factors)
    coverage = round(len(factors) / (len(factors) + len(missing)), 2) if factors or missing else 0
    normalized = round(total / maximum * 100) if maximum else None
    if normalized is None:
        level = "无法评估"
    elif coverage < 0.75:
        level = "数据不足"
    elif normalized >= 65:
        level = "高风险"
    elif normalized >= 40:
        level = "中高风险"
    elif normalized >= 20:
        level = "中等风险"
    else:
        level = "相对较低"

    return {
        "score": normalized,
        "raw_score": total,
        "max_score": maximum,
        "level": level,
        "coverage": coverage,
        "factor_count": len(factors),
        "missing_fields": missing,
        "factors": factors,
        "warnings": [
            "这是规则化风险筛查，不是违约概率或收益预测。",
            "强赎价格接近度不代表强赎累计天数条件已满足；请核对交易所公告。",
            "未纳入历史波动率、盘口深度、评级展望及最新公告时，结论可能不完整。",
        ],
        "as_of": today.isoformat(),
        "terms_updated_at": terms.get("updated_at"),
    }
