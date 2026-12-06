#!/usr/bin/env python3
"""V1-RECOVERY.2B 新建發布安全閘門（預設拒絕）。不是原始 V1 閘門的恢復。
結束碼：0 通過；1 有違規（停止發布）；2 閘門自身執行失敗（同樣停止發布）。"""
import argparse, csv, fnmatch, hashlib, io, json, os, re, sys
from urllib.parse import urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import gate_p0 as P0  # V1-INTEGRATION-FINAL：P0 缺口修復（WebP 區塊、欄位白名單、教學版遊戲）
TEXT_EXT = {'.html', '.htm', '.js', '.mjs', '.css', '.json', '.csv', '.txt', '.svg', '.sha256', '.xml'}
IMG_EXT = {'.jpg', '.jpeg', '.png', '.webp', '.tif', '.tiff', '.gif'}
CHECKS = {
 'G01': '草稿及未公開活動', 'G02': '未確認公開授權的圖片及資料', 'G03': 'EXIF／GPS／XMP 等敏感中繼資料',
 'G04': '原始照片及不應公開的原始素材', 'G05': '內部行政備註', 'G06': '內部測試及預覽資料',
 'G07': '憑證、API 金鑰及環境變數', 'G08': '後台原始碼及非公開設定', 'G09': 'Git 資料及備份檔',
 'G10': '暫緩公開功能資料（社團、走讀紀錄、展示館）', 'G11': '未核准的外部圖片引用', 'G12': '不在允許清單內的檔案',
 'G13': '圖片缺檔及錯誤路徑', 'G14': '發布產物容量', 'G15': '發布產物與來源清單一致性',
 'G16': '公開資料欄位白名單（內部欄位不得進入公開資料）', 'G17': '原始教學版遊戲／教師管理功能', 'G18': '展示館項目核准及素材台帳（逐檔雜湊）'}

def glob_to_re(pat):
    out, i = '', 0
    while i < len(pat):
        c = pat[i]
        if pat.startswith('**/', i): out += '(?:.*/)?'; i += 3; continue
        if pat.startswith('**', i): out += '.*'; i += 2; continue
        if c == '*': out += '[^/]*'
        elif c == '?': out += '[^/]'
        else: out += re.escape(c)
        i += 1
    return re.compile('^' + out + '$')

def load_allowlist(path):
    allow, deny = [], []
    for line in open(path, encoding='utf-8'):
        line = line.strip()
        if not line or line.startswith('#'): continue
        k, _, v = line.partition(':')
        v = v.strip()
        if k == 'allow': allow.append((v, glob_to_re(v)))
        elif k == 'deny': deny.append((v, glob_to_re(v)))
        else: raise ValueError('allowlist 無法解析：' + line)
    return allow, deny

ALLOWED_STATUS = {'existing-public', 'approved', 'school-approved', 'derived-from-formal-publication'}
BLOCK_STATUS = {'pending-school', 'prohibited'}

def load_approvals(path):
    """讀取公開核准紀錄。只有狀態屬 ALLOWED_STATUS 的列算「已核准可公開」；
    pending-school／prohibited 的列不會放行，且會被記在 '__pending__'／'__prohibited__'（供閘門回報明確原因）；
    出現未知狀態或缺少必要欄位＝紀錄本身不可信，直接丟出例外（閘門回報 GATE_ERROR，停止發布）。"""
    ap = {'__pending__': set(), '__prohibited__': set()}
    with open(path, encoding='utf-8-sig', newline='') as f:
        rd = csv.DictReader(f)
        if not rd.fieldnames or any(c not in rd.fieldnames for c in ('kind', 'key', 'status')):
            raise ValueError('核准紀錄缺少 kind／key／status 欄位')
        for r in rd:
            st = (r['status'] or '').strip()
            if st in ALLOWED_STATUS: ap.setdefault(r['kind'], set()).add(r['key'])
            elif st == 'pending-school': ap['__pending__'].add(r['kind'] + ':' + r['key'])
            elif st == 'prohibited': ap['__prohibited__'].add(r['kind'] + ':' + r['key'])
            else: raise ValueError('核准紀錄含未知狀態：%r（%s:%s）' % (st, r['kind'], r['key']))
    return ap

def blocked_reason(ap, kind, key):
    if kind + ':' + key in ap['__prohibited__']: return '（核准紀錄明確標示：禁止公開）'
    if kind + ':' + key in ap['__pending__']: return '（核准紀錄標示：待校方確認）'
    return ''

def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''): h.update(b)
    return h.hexdigest()

def owner_of(rel):
    """回傳 (kind,key)：圖片所屬項目；None 表示不屬於任何已定義項目。"""
    m = re.match(r'^public/images/(?:display/)?activities/([0-9]{3}-[0-9]{3})/', rel)
    if m: return ('activity', m.group(1))
    m = re.match(r'^public/images/(?:display/)?class-results/(CR-[0-9]{3}-[0-9]{3})/', rel)
    if m: return ('class-result', m.group(1))
    return None

def read_text(path):
    try: return open(path, encoding='utf-8-sig', errors='replace').read()
    except Exception: return ''

def csv_rows(text):
    return list(csv.DictReader(io.StringIO(text)))

def activities_text(root):
    """回傳 (來源檔, csv文字) 清單：activities.csv 與 activities-data.js 內嵌 CSV。"""
    out = []
    p = os.path.join(root, 'activities.csv')
    if os.path.isfile(p): out.append(('activities.csv', read_text(p)))
    p = os.path.join(root, 'activities-data.js')
    if os.path.isfile(p):
        m = re.search(r'`(.*)`', read_text(p), re.S)
        if m: out.append(('activities-data.js', m.group(1)))
    return out

GPS_XMP = re.compile(rb'GPSLatitude|GPSLongitude|exif:GPS|GPSAltitude', re.I)
PERSONAL_TAGS = {0x013B: 'Artist', 0xA430: 'CameraOwnerName', 0xA431: 'BodySerialNumber', 0xA435: 'LensSerialNumber', 0x9C9D: 'XPAuthor'}

def image_meta_issues(path):
    """回傳 (blocking, warnings)。"""
    from PIL import Image
    blk, warn = [], []
    raw = open(path, 'rb').read()
    if GPS_XMP.search(raw): blk.append('含 GPS 字樣（EXIF／XMP）')
    if b'<x:xmpmeta' in raw or b'http://ns.adobe.com/xap/1.0/' in raw: blk.append('含 XMP 封包')
    try:
        im = Image.open(path)
        ex = im.getexif()
        if ex:
            if 0x8825 in ex and dict(ex.get_ifd(0x8825)): blk.append('EXIF GPS IFD 有內容')
            for t, n in PERSONAL_TAGS.items():
                if t in ex and str(ex.get(t)).strip(): blk.append('EXIF 含 ' + n)
            sub = ex.get_ifd(0x8769)
            for t, n in PERSONAL_TAGS.items():
                if t in sub and str(sub.get(t)).strip(): blk.append('EXIF 含 ' + n)
            if 0x010F in ex or 0x0110 in ex: warn.append('EXIF 含相機廠牌／型號')
        if b'photoshop' in raw[:65536].lower() or b'Photoshop 3.0' in raw[:65536]: warn.append('含 IPTC/Photoshop 區塊')
    except Exception as e:
        warn.append('無法解析影像中繼資料：' + type(e).__name__)
    return blk, warn

SECRET_PATTERNS = [
 (re.compile(r'eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}'), 'JWT／金鑰字串'),
 (re.compile(r'sb_secret_[A-Za-z0-9_-]{8,}'), 'Supabase secret key'),
 (re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----'), '私密金鑰'),
 (re.compile(r'\bgh[pousr]_[A-Za-z0-9]{20,}'), 'GitHub token'),
 (re.compile(r'\bAKIA[0-9A-Z]{16}\b'), 'AWS access key'),
 (re.compile(r'SUPABASE_SERVICE_ROLE_KEY\s*[=:]\s*["\']?[A-Za-z0-9._-]{8,}'), 'service role 賦值'),
 (re.compile(r'(?i)\b(password|passwd|api[_-]?key|secret)\s*[=:]\s*["\'][^"\']{6,}["\']'), '憑證賦值'),
]
INTERNAL_MARKS = ['yimi-preview-banner', 'yimi-preview-badge', '內部預覽版', '內部預覽草稿', '預覽照片清單', '授權未確認（僅預覽）']
IMG_URL = re.compile(r'(?:src|href|poster)=["\'](https?://[^"\']+\.(?:jpe?g|png|webp|gif|svg)[^"\']*)["\']|url\(\s*["\']?(https?://[^)"\']+)', re.I)
HTTP_IMG_ANY = re.compile(r'https?://[^\s"\'`<>)]+\.(?:jpe?g|png|webp|gif)(?:\?[^\s"\'`<>)]*)?', re.I)

def run(candidate, allowlist, approvals, hosts_file, max_mb, warn_mb, alert_mb, source_map=None):
    root = os.path.abspath(candidate)
    if not os.path.isdir(root): raise FileNotFoundError('候選資料夾不存在：' + root)
    allow, deny = load_allowlist(allowlist)
    ap = load_approvals(approvals)
    hosts = set(l.strip().lower() for l in open(hosts_file, encoding='utf-8') if l.strip() and not l.startswith('#')) if hosts_file and os.path.isfile(hosts_file) else set()
    V = []  # (check, path, detail)
    W = []
    files = []
    for dp, dn, fn in os.walk(root):
        for f in fn:
            full = os.path.join(dp, f)
            rel = os.path.relpath(full, root).replace(os.sep, '/')
            files.append((rel, full))
        # 目錄名也納入（例如 .git）
        for d in dn:
            rel = os.path.relpath(os.path.join(dp, d), root).replace(os.sep, '/')
            if d == '.git': V.append(('G09', rel + '/', '含 .git 資料夾'))
    files.sort()
    total = 0
    for rel, full in files:
        total += os.path.getsize(full)
        lower = rel.lower()
        ext = os.path.splitext(lower)[1]
        # --- 允許清單（G12）與分類型拒絕（G04/G08/G09/G10/G07/G06）
        denied = next((p for p, r in deny if r.match(rel)), None)
        if denied:
            cat = 'G12'
            if re.search(r'(^|/)\.git(/|$)|\.bundle$|\.zip$|\.tar|backup|\.bak|\.orig|\.swp', lower): cat = 'G09'
            elif re.search(r'(^|/)\.env', lower): cat = 'G07'
            elif re.match(r'^(admin|supabase|tools|tests|schemas|src|config|release|recovery)/', lower) or lower.endswith('.md') or '.test.' in lower or '/fixtures/' in lower: cat = 'G08'
            elif re.search(r'clubs|walking-records|exhibition|展示館', lower): cat = 'G10'
            elif re.match(r'^public/images/(activities|class-results)/', lower) or lower.startswith('public/docs') or lower.startswith('public/audio'): cat = 'G04'
            elif '預覽照片清單' in rel: cat = 'G06'
            elif lower.endswith('.sql') or lower.endswith('.log'): cat = 'G09'
            V.append((cat, rel, '符合拒絕規則 ' + denied))
            continue
        if not any(r.match(rel) for _, r in allow):
            V.append(('G12', rel, '不在允許清單內'))
            continue
        # --- 圖片：所屬項目核准（G02）與中繼資料（G03）
        if ext in IMG_EXT:
            ow = owner_of(rel)
            if ow:
                if ow[1] not in ap.get(ow[0], set()): V.append(('G02', rel, '所屬 %s %s 沒有公開核准紀錄%s' % (ow + (blocked_reason(ap, *ow),))))
            elif rel.startswith('public/images/') or rel.startswith('assets/images/') or rel.startswith('v1/assets/'):
                if not any(rel == k or rel.startswith(k.rstrip('/') + '/') or rel.startswith(k) for k in ap.get('asset-group', set())):
                    V.append(('G02', rel, '素材群組沒有公開核准紀錄'))
            b, w = image_meta_issues(full)
            if ext == '.webp':
                with open(full, 'rb') as fh: b = b + P0.webp_issues(fh.read())
            for x in b: V.append(('G03', rel, x))
            for x in w: W.append((rel, x))
            if re.search(r'(^|/)(IMG|DSC|DJI|PXL|MVIMG)[_-]?\d{3,}', os.path.basename(rel), re.I) or '原始' in rel or '/raw/' in lower or '/original' in lower:
                V.append(('G04', rel, '檔名或路徑像原始照片'))
        # --- 文字內容掃描
        if ext in TEXT_EXT:
            t = read_text(full)
            for pat, name in SECRET_PATTERNS:
                if pat.search(t): V.append(('G07', rel, '疑似' + name))
            for mk in INTERNAL_MARKS:
                if mk in ('內部預覽草稿', '內部預覽版') and ext == '.js' and rel != 'activities-data.js': continue  # 程式碼中的草稿過濾判斷式，不是資料外洩
                if mk in t and rel != 'PUBLISH_MANIFEST.sha256': V.append(('G06', rel, '含內部預覽／測試標記「%s」' % mk))
            if re.search(r'\binternalNotes\b|內部行政備註|內部備註', t): V.append(('G05', rel, '含內部行政備註欄位或字樣'))
            for x in P0.data_field_issues(rel, t): V.append(('G16', rel, x))
            if ext in ('.html', '.htm', '.js'):
                for x in P0.game_issues(rel, None, sha256(full), t): V.append(('G17', rel, x))
            if ext in ('.html', '.htm', '.js', '.css', '.json', '.csv'):
                for m in HTTP_IMG_ANY.finditer(t):
                    host = (urlparse(m.group(0)).hostname or '').lower()
                    if host not in hosts: V.append(('G11', rel, '外部圖片引用 %s（主機未核准）' % host))
                for m in IMG_URL.finditer(t):
                    u = m.group(1) or m.group(2)
                    host = (urlparse(u).hostname or '').lower()
                    if host not in hosts: V.append(('G11', rel, '外部圖片引用 %s（主機未核准）' % host))
    # --- 資料層：草稿／核准／備註（G01 G02 G05）
    for src, text in activities_text(root):
        try: rows = csv_rows(text)
        except Exception as e: V.append(('G01', src, 'CSV 無法解析：' + str(e))); continue
        for r in rows:
            aid = r.get('活動ID', '')
            if aid not in ap.get('activity', set()): V.append(('G01', src, '活動 %s 不在核准紀錄（草稿或未公開）%s' % (aid, blocked_reason(ap, 'activity', aid))))
            if re.search(r'草稿|內部預覽|待確認|未確認', r.get('備註', '')): V.append(('G01', src, '活動 %s 備註標示草稿／未確認' % aid))
            elif r.get('備註', '').strip(): V.append(('G05', src, '活動 %s 有備註內容（可能為內部備註）' % aid))
            if r.get('是否公開', '') != '是': V.append(('G01', src, '活動 %s 是否公開≠是' % aid))
    cj = os.path.join(root, 'data/class-results.json')
    if os.path.isfile(cj):
        try: items = json.load(open(cj, encoding='utf-8'))
        except Exception as e: V.append(('G01', 'data/class-results.json', 'JSON 無法解析：' + str(e))); items = []
        for x in items:
            cid = x.get('id', '')
            if cid not in ap.get('class-result', set()): V.append(('G01', 'data/class-results.json', '班級成果 %s 不在核准紀錄' % cid))
            if x.get('publicationStatus') != 'approved': V.append(('G01', 'data/class-results.json', '班級成果 %s 狀態 %s' % (cid, x.get('publicationStatus'))))
            if str(x.get('remarks') or '').strip() and cid not in ap.get('remark', set()): V.append(('G05', 'data/class-results.json', '班級成果 %s 有未核准的備註' % cid))
    for rel, d in P0.exhibition_issues(root, files, ap, sha256): V.append(('G18', rel, d))
    # --- 圖片缺檔（G13）
    mapfile = os.path.join(root, 'data/image-display-map-data.js')
    dmap = {}
    if os.path.isfile(mapfile):
        m = re.search(r'=\s*(\{.*\})\s*;?\s*$', read_text(mapfile), re.S)
        if m:
            try: dmap = json.loads(m.group(1))
            except Exception: W.append(('data/image-display-map-data.js', '對照表無法解析'))
    existing = set(rel for rel, _ in files)
    lower_existing = {}
    for rel in existing: lower_existing.setdefault(rel.lower(), []).append(rel)
    def norm(src, aid):  # 與前台 script.js normalizeImagePath 相同規則
        clean = re.sub(r'^/+', '', src.strip())
        if clean.startswith('public/'): return clean
        if clean.startswith('images/'): return 'public/' + clean
        if '/' in clean: return clean
        return 'public/images/activities/%s/%s' % (aid, clean)
    def ref_ok(ref, who, aid=''):
        ref = norm(ref.split('?')[0].split('#')[0], aid)
        if not ref or ref.startswith('data:'): return
        if ref in existing: return
        disp = dmap.get(ref.lower())
        if disp and disp.get('d') in existing: return
        if ref.lower() in lower_existing: V.append(('G13', who, '路徑大小寫不符：%s' % ref)); return
        V.append(('G13', who, '圖片缺檔：%s' % ref))
    for src, text in activities_text(root):
        try: rows = csv_rows(text)
        except Exception: continue
        for r in rows:
            for fld in ('封面照片路徑', '成果照片路徑'):
                for p in [x.strip() for x in re.split(r'[,\n]', r.get(fld, '')) if x.strip()]:
                    if not p.startswith('http'): ref_ok(p, '%s:%s:%s' % (src, r.get('活動ID'), fld), r.get('活動ID', ''))
    if os.path.isfile(cj):
        for x in items:
            for p in [x.get('coverImage', '')] + list(x.get('images') or []):
                if p and not str(p).startswith('http'): ref_ok(str(p), 'class-results:' + x.get('id', ''), x.get('id', ''))
    ph = os.path.join(root, 'data/platform-home.json')
    if os.path.isfile(ph):
        for p in re.findall(r'"((?:public|assets|v1)/[^"]+\.(?:jpg|jpeg|png|webp|svg))"', read_text(ph)): ref_ok(p, 'platform-home.json')
    for rel in existing:
        if rel.endswith('.html'):
            base = os.path.dirname(rel)
            for p in re.findall(r'<img[^>]+src=["\']([^"\':]+)["\']', read_text(os.path.join(root, rel))):
                ref_ok(os.path.normpath(os.path.join(base, p)).replace(os.sep, '/'), rel)
    # --- 容量（G14）
    mb = total / 1000000  # V1-INTEGRATION-FINAL：以十進位 MB（1 MB = 1,000,000 bytes）判定；MiB 較寬鬆，不得混用
    if mb > max_mb: V.append(('G14', '(整體)', '容量 %.1f MB 超過上限 %d MB' % (mb, max_mb)))
    elif mb > warn_mb: W.append(('(整體)', '容量 %.1f MB 超過目標 %d MB（未超上限）' % (mb, warn_mb)))
    if mb > alert_mb: V.append(('G14', '(整體)', '容量超過長期預警 %d MB' % alert_mb))
    for rel, full in files:
        if os.path.getsize(full) > 50 * 1000000: V.append(('G14', rel, '單檔超過 50 MB'))
    # --- 清單一致性（G15）
    man = os.path.join(root, 'PUBLISH_MANIFEST.sha256')
    if not os.path.isfile(man): V.append(('G15', 'PUBLISH_MANIFEST.sha256', '缺少發布清單'))
    else:
        listed = {}
        for line in read_text(man).splitlines():
            m = re.match(r'^([0-9a-f]{64})\s+\*?(.+)$', line.strip())
            if m: listed[m.group(2)] = m.group(1)
        actual = {rel: full for rel, full in files if rel != 'PUBLISH_MANIFEST.sha256'}
        for rel in sorted(set(actual) - set(listed)): V.append(('G15', rel, '檔案不在發布清單內'))
        for rel in sorted(set(listed) - set(actual)): V.append(('G15', rel, '清單列出但檔案不存在'))
        for rel in sorted(set(actual) & set(listed)):
            if sha256(actual[rel]) != listed[rel]: V.append(('G15', rel, 'SHA-256 與清單不符'))
    if source_map:
        sm = {}
        with open(source_map, encoding='utf-8-sig', newline='') as f:
            for r in csv.DictReader(f): sm[r['candidate_path']] = r
        for rel, full in files:
            if rel == 'PUBLISH_MANIFEST.sha256': continue
            r = sm.get(rel)
            if not r: V.append(('G15', rel, '沒有來源紀錄'))
            elif sha256(full) != r['candidate_sha256']: V.append(('G15', rel, '與來源紀錄的產出 SHA 不符'))
    return {'files': len(files), 'bytes': total, 'violations': V, 'warnings': W}

def main(argv=None):
    ap = argparse.ArgumentParser(description='V1 新建發布安全閘門')
    ap.add_argument('--candidate', required=True)
    ap.add_argument('--allowlist', default=os.path.join(HERE, 'public-allowlist.txt'))
    ap.add_argument('--approvals', default=os.path.join(HERE, 'approvals/public-approvals.csv'))
    ap.add_argument('--hosts', default=os.path.join(HERE, 'approvals/approved-external-hosts.txt'))
    ap.add_argument('--source-map', default=None)
    ap.add_argument('--max-mb', type=int, default=400)
    ap.add_argument('--warn-mb', type=int, default=300)
    ap.add_argument('--alert-mb', type=int, default=600)
    ap.add_argument('--report', default=None)
    a = ap.parse_args(argv)
    try:
        res = run(a.candidate, a.allowlist, a.approvals, a.hosts, a.max_mb, a.warn_mb, a.alert_mb, a.source_map)
    except Exception as e:
        print('GATE_ERROR（閘門執行失敗，停止發布）：%s: %s' % (type(e).__name__, e), file=sys.stderr)
        if a.report: json.dump({'status': 'GATE_ERROR', 'error': str(e)}, open(a.report, 'w', encoding='utf-8'), ensure_ascii=False)
        return 2
    by = {}
    for c, p, d in res['violations']: by.setdefault(c, []).append((p, d))
    status = 'BLOCKED' if res['violations'] else 'PASS'
    print('GATE %s：%d 個檔案，%.1f MB，違規 %d 項，警告 %d 項' % (status, res['files'], res["bytes"] / 1000000, len(res['violations']), len(res['warnings'])))
    for c in sorted(by):
        print(' %s %s：%d 項' % (c, CHECKS[c], len(by[c])))
        for p, d in by[c][:5]: print('    - %s｜%s' % (p, d))
    if a.report:
        json.dump({'status': status, 'files': res['files'], 'bytes': res['bytes'], 'by_check': {c: len(by.get(c, [])) for c in CHECKS},
                   'violations': [{'check': c, 'path': p, 'detail': d} for c, p, d in res['violations']],
                   'warnings': [{'path': p, 'detail': d} for p, d in res['warnings']]}, open(a.report, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    return 1 if res['violations'] else 0

if __name__ == '__main__':
    try: sys.exit(main())
    except SystemExit: raise
    except BaseException as e:
        print('GATE_ERROR（未預期例外，停止發布）：%s' % e, file=sys.stderr); sys.exit(2)
