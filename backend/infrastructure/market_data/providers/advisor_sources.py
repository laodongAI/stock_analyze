"""Small, bounded public-data reads for the advisor. No trading credentials or order actions."""
from datetime import date, datetime, timedelta
from functools import lru_cache
import hashlib
import io
import math
import re
import threading
import time

import requests

from application.services.risk_advisor import SHANGHAI
from infrastructure.market_data.providers import sina
from infrastructure.repositories.advisor_context import broker_snapshot, profile_links, sector_proof
from stock_analysis import em_sync

_INDEX = ("sh000001", "sz399001", "sz399006")
_CN = "https://www.cninfo.com.cn/"
_PDF = "https://static.cninfo.com.cn/"
_lock = threading.Lock()


def parse_book(body):
    f = body.split(",")
    if len(f) < 32:
        raise ValueError("快照截断")
    stamp = datetime.strptime(f[30]+" "+f[31], "%Y-%m-%d %H:%M:%S")
    prev, price = float(f[2]), float(f[3])
    if not all(math.isfinite(v) and v > 0 for v in (price, prev)):
        raise ValueError("无有效成交")
    def levels(start):
        result = []
        for i in range(start, start+10, 2):
            try:
                volume, level = int(f[i]), float(f[i+1])
                valid = volume>0 and math.isfinite(level) and level>0
            except ValueError:
                valid = False
            result.append([level, volume] if valid else None)
        return result
    bids, asks = levels(10), levels(20)
    if any(a and b and a[0] <= b[0] for a, b in zip(bids, bids[1:])) or any(
            a and b and a[0] >= b[0] for a,b in zip(asks,asks[1:])):
        raise ValueError("五档顺序异常")
    spread = None
    if bids[0] and asks[0] and asks[0][0] > bids[0][0]:
        spread = (asks[0][0]-bids[0][0])/((asks[0][0]+bids[0][0])/2)*10000
    return dict(time=stamp.isoformat(" "), price=price, change=(price/prev-1)*100,
                bids=bids, asks=asks, spread=spread)


@lru_cache(maxsize=256)
def _quotes(symbols, bucket):
    text = sina._get_text(sina._HQ_URL+",".join(symbols), decode="gbk", timeout=4)
    result = {}
    for m in sina._HQ_LINE.finditer(text):
        symbol = m.group("sym")
        if symbol not in symbols:
            continue
        try:
            result[symbol] = parse_book(m.group("body"))
        except (ValueError, OverflowError):
            continue
    return result


def depth(reader, code):
    profile = profile_links(reader, code)
    bond, stock = sina.bond_symbol(code), sina.stock_symbol(profile["stock_code"])
    try:
        data = _quotes((bond,stock,*_INDEX), int(time.monotonic()//5))
    except Exception:
        data = {}
    try:
        client = em_sync.panel_status()
        connected = bool(client.get("running") and client.get("state")=="trade")
    except Exception:
        connected = False
    clock = datetime.now(SHANGHAI)
    return dict(code=code, stock_code=profile["stock_code"], bond=data.get(bond), stock=data.get(stock),
                indices={k[2:]:{key:data[k][key] for key in ("time","price","change")} for k in _INDEX if k in data},
                checked=clock.isoformat(), connected=connected, broker=broker_snapshot(reader, code, clock),
                breadth=sector_proof(reader, profile["industry"], profile["stock_code"], clock),
                source="sina_hq", execution_authorized=False)


def _date(raw):
    return datetime.strptime(raw, "%Y年%m月%d日").date().isoformat()


def extract_notice(text, code, stock):
    """Only recognize explicit, labelled fields in a matching issuer document."""
    text = re.sub(r"\s+", "", text)
    if not (re.search(r"(?:转债|债券|可转债)代码[:：]"+code+r"(?!\d)", text[:900]) and
            re.search(r"(?:证券|股票)代码[:：]"+stock+r"(?!\d)", text[:900])):
        return {}
    fields = {}
    day = r"(\d{4}年\d{1,2}月\d{1,2}日)"
    window = re.search(r"回售(?:申报)?期(?:间)?[:：]"+day+r"(?:至|—|-)"+day, text)
    if window:
        first, last = map(_date, window.groups())
        if first <= last:
            fields["sellback"] = [first,last]
            fields["conversion_paused"] = bool(re.search(r"回售期(?:间|内).{0,20}(?:停止|暂停)转股", text))
    for label, key in (("最后交易日","last_trade"),("赎回登记日","record_date"),
                       ("赎回日","call_date"), ("最后转股日","last_conversion"),
                       ("转股价格调整生效日","effective_date")):
        values = {_date(v) for v in re.findall(label+r"[:：]"+day,text)}
        if len(values)==1:
            fields[key] = values.pop()
    adjustment = re.search(r"调整后(?:的)?转股价格[:：](\d+(?:\.\d+)?)元",text)
    if adjustment and "effective_date" in fields and float(adjustment[1])>0:
        fields["new_conversion"] = float(adjustment[1])
    if re.search(r"不(?:行使.{0,18})?提前赎回",text[:1200]):
        fields["no_call_notice"] = True
    elif "record_date" in fields and ("last_trade" in fields or "call_date" in fields):
        fields["call"] = True
    return fields


@lru_cache(maxsize=256)
def _document(path, code, stock):
    import pdfplumber
    with requests.get(_PDF+path, timeout=6, stream=True, allow_redirects=False) as response:
        response.raise_for_status()
        content = bytearray()
        for chunk in response.iter_content(65536):
            content.extend(chunk)
            if len(content)>5_000_000:
                raise ValueError("文档过大")
    if not content.startswith(b"%PDF"):
        raise ValueError("非 PDF 响应")
    with pdfplumber.open(io.BytesIO(content)) as doc:
        text = "".join(p.extract_text() or "" for p in doc.pages[:2])
    return dict(fields=extract_notice(text,code,stock), sha256=hashlib.sha256(content).hexdigest())


@lru_cache(maxsize=128)
def _notices(code, stock, name, today, bucket):
    query = dict(pageSize=30, column="sse" if stock.startswith("6") else "szse", tabName="fulltext",
                 stock=stock+",", searchkey=name, seDate=f"{today-timedelta(days=90)}~{today}", isHLtitle="false")
    docs = []
    total = 0
    seen = set()
    reliable = True
    with _lock:
        for page in (1,2,3):
            r = requests.post(_CN+"new/hisAnnouncement/query", data=dict(query,pageNum=page),
                              headers={"Referer":_CN,"User-Agent":"Mozilla/5.0"},timeout=5,allow_redirects=False)
            r.raise_for_status()
            payload = r.json()
            reported = max(int(payload.get(k) or 0) for k in ("totalAnnouncement","totalRecordNum"))
            if total and reported and reported != total:
                reliable = False
            total = max(total, reported)
            entries = payload.get("announcements") or []
            for item in entries:
                path, title = item.get("adjunctUrl") or "", item.get("announcementTitle") or ""
                identity = item.get("announcementId") or path
                if not identity or identity in seen:
                    reliable = False
                seen.add(identity)
                if item.get("secCode")!=stock or not re.fullmatch(r"finalpage/\d{4}-\d{2}-\d{2}/\d+\.pdf",path,re.I):
                    reliable = False
                    continue
                if date.fromisoformat(path.split("/")[1]) > today or not re.search(
                        "赎回|回售|下修|向下修正|调整转股|转股价格|暂停转股|停止交易|摘牌|退市|评级下调",title):
                    continue
                if re.search("核查意见|法律意见|受托管理|律师事务所",title):
                    continue
                if any(x["url"]==_PDF+path for x in docs):
                    continue
                doc = dict(title=title, day=path.split("/")[1], url=_PDF+path, fields={})
                if len(docs)<4:
                    try:
                        doc.update(_document(path,code,stock))
                    except Exception:
                        doc["error"] = "正文未核实"
                docs.append(doc)
            if not entries or (not payload.get("hasMore") and
                               (len(seen)>=total if total else len(entries)<query["pageSize"])):
                break
    complete = reliable and total>0 and total==len(seen) and not payload.get("hasMore") and len(docs)<=12
    return dict(code=code, source="巨潮资讯", checked=datetime.now(SHANGHAI).isoformat(), items=docs[:12],
                fetched=len(seen),total=total or None, search_complete=complete, semantic_complete=False,
                execution_authorized=False)


def disclosures(reader, code):
    link = profile_links(reader, code)
    return _notices(code, link["stock_code"], link["name"], datetime.now(SHANGHAI).date(),int(time.monotonic()//900))
