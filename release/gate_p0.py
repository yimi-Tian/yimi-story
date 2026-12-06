"""V1-INTEGRATION-FINAL 新增：修復三項 P0 發布閘門缺口（WebP 中繼資料、公開資料欄位白名單、原始教學版遊戲）。
檢查「實際檔案內容」，不依副檔名或頁面是否渲染判定。"""
import csv, json, os, re, struct

HERE = os.path.dirname(os.path.abspath(__file__))
_WL = None

def whitelist():
    global _WL
    if _WL is None:
        _WL = json.load(open(os.path.join(HERE, 'approvals/public-field-whitelist.json'), encoding='utf-8'))
    return _WL

# ---------------- P0-01：WebP 中繼資料（解析 RIFF 區塊，不只看 GPS 字樣） ----------------
def webp_chunks(raw):
    """回傳 (chunks, error)。chunks＝[(FourCC, size)]。"""
    if len(raw) < 12 or raw[:4] != b'RIFF' or raw[8:12] != b'WEBP':
        return [], 'RIFF/WEBP 檔頭不符'
    riff_size = struct.unpack('<I', raw[4:8])[0]
    out, i = [], 12
    while i + 8 <= len(raw):
        tag = raw[i:i + 4].decode('latin1')
        n = struct.unpack('<I', raw[i + 4:i + 8])[0]
        if i + 8 + n > len(raw) + 1: return out, '區塊 %s 長度超出檔案（檔案可能被截斷或竄改）' % tag
        out.append((tag, n))
        i += 8 + n + (n % 2)
    if riff_size + 8 != len(raw) and riff_size + 9 != len(raw) and riff_size + 8 > len(raw):
        return out, 'RIFF 宣告長度與檔案不符'
    return out, None

def webp_issues(raw):
    """回傳 (blocking, notes)。EXIF／XMP／ICCP 一律阻擋（既有發布規格：WebP 不得含此三種區塊）；GPS 字樣另標示。"""
    chunks, err = webp_chunks(raw)
    blk = []
    if err: blk.append('WebP 結構無法確認：' + err)
    tags = {t for t, _ in chunks}
    if 'EXIF' in tags: blk.append('WebP 含 EXIF 區塊（可能含拍攝時間、裝置、GPS）')
    if 'XMP ' in tags: blk.append('WebP 含 XMP 區塊（可能含作者、軟體、GPS 等私人資訊）')
    if 'ICCP' in tags: blk.append('WebP 含 ICC 色彩描述檔（依既有發布規格須移除；非私人資訊，但規格不允許）')
    if re.search(rb'GPSLatitude|GPSLongitude|exif:GPS|GPSAltitude|GPSInfo', raw, re.I): blk.append('WebP 含 GPS 資訊字樣')
    return blk

# ---------------- P0-02：公開資料欄位白名單 ----------------
DATA_JS = re.compile(r'^(data/[^/]+-data\.js|activities-data\.js|content-data\.js|local-exploration-data\.js|exhibition/(exhibition|reader)-data\.js)$')
DATA_JSON = re.compile(r'^(data/[^/]+\.json|exhibition/[^/]+\.json)$')

def _keys(o, s):
    if isinstance(o, dict):
        for a, b in o.items(): s.add(a); _keys(b, s)
    elif isinstance(o, list):
        for x in o: _keys(x, s)

def _json_after_assign(text):
    m = re.search(r'=\s*([\[{])', text)
    if not m: return None
    s = text[m.start(1):].rstrip().rstrip(';')
    try: return json.loads(s)
    except Exception: return None

def data_field_issues(rel, text):
    """回傳違規描述清單。涵蓋 CSV 欄名、JSON／JS 資料中的鍵名。"""
    W = whitelist(); out = []
    bad = re.compile('^(?:' + '|'.join(re.escape(k) for k in W['forbidden_keys']) + ')$', re.I)
    if rel in ('activities.csv', 'activities-data.js'):
        m = re.search(r'`([^\n`]*)\n', text) if rel.endswith('.js') else None
        head = m.group(1) if m else text.split('\n', 1)[0].lstrip('﻿')
        cols = [c.strip() for c in head.split(',')]
        for c in cols:
            if c not in W['activities_csv']: out.append('活動資料含未核准欄位「%s」' % c)
    if DATA_JSON.match(rel) or DATA_JS.match(rel):
        obj = None
        if rel.endswith('.json'):
            try: obj = json.loads(text)
            except Exception: obj = None
        else: obj = _json_after_assign(text)
        if obj is not None:
            ks = set(); _keys(obj, ks)
            for k in sorted(ks):
                if bad.search(k): out.append('資料含禁止的內部欄位鍵「%s」' % k)
            if rel.endswith('class-results.json') or rel.endswith('class-results-data.js'):
                kk = set()
                for it in obj: kk |= set(it.keys())
                for k in sorted(kk - set(W['class_results'])): out.append('班級成果含未核准欄位「%s」' % k)
            if rel.startswith('exhibition/exhibition-data'):
                kk = set()
                for it in obj.get('items', []): kk |= set(it.keys())
                for k in sorted(kk - set(W['exhibition_item'])): out.append('展示館項目含未核准欄位「%s」' % k)
        else:
            for m in re.finditer(r'["\']?([A-Za-z_][A-Za-z0-9_]*)["\']?\s*:', text):
                if bad.search(m.group(1)): out.append('資料含禁止的內部欄位鍵「%s」' % m.group(1))
    return out

# ---------------- P0-03：原始教學版遊戲 ----------------
GAME_FORBIDDEN = re.compile(r'ADMIN_PIN|pinPad|exportCSV|openAdmin|工作人員統計|工作人員密碼|管理PIN|管理密碼|教師管理|CSV匯出|匯出\s*CSV|匯出.{0,4}統計|裝置名稱|裝置姓名|deviceName')
GAME_SIGNATURE = re.compile(r'守護小隊')

def approved_games():
    p = os.path.join(HERE, 'approvals/approved-games.csv'); out = {}
    if os.path.isfile(p):
        for r in csv.DictReader(open(p, encoding='utf-8-sig')): out[r['sha256'].lower()] = r['path']
    return out

def game_issues(rel, raw, sha, text):
    out = []
    if GAME_FORBIDDEN.search(text): out.append('含原始教學版遊戲的教師管理功能字樣（%s）' % GAME_FORBIDDEN.search(text).group(0))
    if rel.endswith('.html') and GAME_SIGNATURE.search(text) and 'game' in rel.lower():
        ap = approved_games()
        if sha.lower() not in ap: out.append('遊戲 HTML 不是已核准的公開體驗版（SHA-256 不在 approved-games.csv）')
        elif ap[sha.lower()] != rel: out.append('已核准遊戲檔出現在未核准的位置')
    return out

# ---------------- 展示館：逐項核准＋逐檔雜湊（G18） ----------------
def exhibition_assets_ledger():
    p = os.path.join(HERE, 'approvals/exhibition-public-assets.csv'); out = {}
    if os.path.isfile(p):
        for r in csv.DictReader(open(p, encoding='utf-8-sig')): out[r['path']] = r['sha256'].lower()
    return out

def exhibition_issues(root, files, ap, sha256):
    """files＝[(rel, full)]。只有核准項目及其台帳內素材可進入公開產物。"""
    out = []
    ex = [(r, f) for r, f in files if r.startswith('exhibition/')]
    if not ex: return out
    ledger = exhibition_assets_ledger()
    for rel, full in ex:
        if rel.startswith('exhibition/assets/'):
            key = rel[len('exhibition/'):]
            if key not in ledger: out.append((rel, '展示館素材不在公開素材台帳（exhibition-public-assets.csv）'))
            elif sha256(full).lower() != ledger[key]: out.append((rel, '展示館素材 SHA-256 與台帳不符（內容被替換或竄改）'))
    dj = os.path.join(root, 'exhibition/exhibition-data.js')
    if not os.path.isfile(dj): out.append(('exhibition/exhibition-data.js', '展示館缺少資料檔'))
    else:
        obj = _json_after_assign(open(dj, encoding='utf-8').read())
        if obj is None: out.append(('exhibition/exhibition-data.js', '展示館資料無法解析'))
        else:
            if obj.get('mode') != 'public': out.append(('exhibition/exhibition-data.js', '展示館資料 mode=%r，正式產物必須是 public' % obj.get('mode')))
            okids = ap.get('exhibition-item', set())
            for it in obj.get('items', []):
                if it.get('id') not in okids: out.append(('exhibition/exhibition-data.js', '展示館項目 %s 不在核准紀錄' % it.get('id')))
                if it.get('link_kind') == 'youtube' or re.match(r'^https?://', str(it.get('link') or '')): out.append(('exhibition/exhibition-data.js', '項目 %s 含未逐項核准的外部連結' % it.get('id')))
    # 參照完整性：資料所指的封面／連結／讀本素材必須實際存在於產物（避免「閘門過、頁面破圖」）
    refs = set()
    if os.path.isfile(dj):
        for m in re.finditer(r'assets/[A-Za-z0-9_./\-]+\.(?:webp|png|jpg|jpeg|svg|html)', open(dj, encoding='utf-8').read()): refs.add(m.group(0))
    rj = os.path.join(root, 'exhibition/reader-data.js')
    if os.path.isfile(rj):
        for m in re.finditer(r'assets/[A-Za-z0-9_./\-]+\.(?:webp|png|jpg|jpeg|svg|html)', open(rj, encoding='utf-8').read()): refs.add(m.group(0))
    for r in sorted(refs):
        if not os.path.isfile(os.path.join(root, 'exhibition', r)): out.append(('exhibition/' + r, '展示館資料引用的素材不存在於公開產物'))
    return out
