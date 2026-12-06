#!/usr/bin/env python3
"""V1-RC1-VALIDATION 6：把通過閘門的公開候選版封裝成「可驗證的單一壓縮檔」，並在 CI／本機驗證。
用法：
  python release/pack_release.py pack   --candidate <候選版資料夾> --out <site-vX.zip>     # 產生 zip 與 .sha256（內容決定性：同一資料夾必得相同 zip）
  python release/pack_release.py verify --zip <site-vX.zip> --sha256 <校方簽核表上的雜湊> --out <解壓資料夾>  # 驗證雜湊、zip 安全性、PUBLISH_MANIFEST 逐檔一致後才解壓
不連網、不推送、不部署。"""
import argparse, hashlib, os, stat, sys, zipfile

MAX_FILES = 20000; MAX_BYTES = 900 * 1000 * 1000      # 低於 Pages 1 GB 上限，並留餘裕

def sha256_file(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''): h.update(b)
    return h.hexdigest()

def pack(cand, out):
    cand = os.path.abspath(cand)
    if os.path.exists(out): sys.exit('輸出檔已存在（不覆蓋）：' + out)
    if not os.path.isfile(os.path.join(cand, 'PUBLISH_MANIFEST.sha256')): sys.exit('候選資料夾缺少 PUBLISH_MANIFEST.sha256，拒絕封裝')
    files = []
    for dp, dn, fn in os.walk(cand):
        dn.sort()
        for f in sorted(fn):
            full = os.path.join(dp, f)
            if os.path.islink(full): sys.exit('含符號連結，拒絕封裝：' + full)
            files.append((os.path.relpath(full, cand).replace(os.sep, '/'), full))
    files.sort()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_STORED) as z:       # 圖片已是壓縮格式，不再壓縮；也讓結果決定性
        for rel, full in files:
            zi = zipfile.ZipInfo(rel, date_time=(2026, 1, 1, 0, 0, 0)); zi.external_attr = (stat.S_IFREG | 0o644) << 16
            with open(full, 'rb') as f: z.writestr(zi, f.read())
    d = sha256_file(out); open(out + '.sha256', 'w', encoding='utf-8').write('%s  %s\n' % (d, os.path.basename(out)))
    print('已封裝 %d 檔 → %s（%d bytes）\nSHA-256：%s' % (len(files), out, os.path.getsize(out), d))

def verify(zp, expect, out):
    if os.path.exists(out): sys.exit('解壓資料夾已存在（不覆蓋）：' + out)
    d = sha256_file(zp)
    if d.lower() != expect.strip().lower(): sys.exit('FAIL：壓縮檔雜湊 %s 與簽核雜湊不符，停止' % d)
    with zipfile.ZipFile(zp) as z:
        infos = z.infolist()
        seen = {}
        for i in infos:                                   # 重複路徑（含大小寫差異）：同名檔案在不同解壓環境可能互相覆蓋
            k = i.filename.lower()
            if k in seen: sys.exit('FAIL：重複路徑：' + i.filename)
            seen[k] = 1
        for i in infos:                                   # 發布包不得自帶核准清單／控制檔／工作流：核准只能來自獨立的可信任來源
            n = i.filename.lower()
            if 'approval' in n or n.startswith(('release/', 'control/', '.github/', '.git/')) or n.endswith('approved-releases.csv'):
                sys.exit('FAIL：發布包內含核准／控制類檔案（不得自帶核准資格）：' + i.filename)
        if len(infos) > MAX_FILES or sum(i.file_size for i in infos) > MAX_BYTES: sys.exit('FAIL：檔案數或總大小超過上限，停止')
        for i in infos:
            n = i.filename
            if n.startswith('/') or '..' in n.split('/') or '\\' in n or ':' in n.split('/')[0]: sys.exit('FAIL：不安全的路徑：' + n)
            if (i.external_attr >> 16) & 0o170000 == stat.S_IFLNK: sys.exit('FAIL：含符號連結：' + n)
        z.extractall(out)
    bad = 0; listed = set()
    for line in open(os.path.join(out, 'PUBLISH_MANIFEST.sha256'), encoding='utf-8'):
        if not line.strip(): continue
        h, rel = line.rstrip('\n').split('  ', 1); listed.add(rel)
        p = os.path.join(out, rel)
        if not os.path.isfile(p) or sha256_file(p) != h: bad += 1
    allf = set()
    for dp, _, fn in os.walk(out):
        for f in fn: allf.add(os.path.relpath(os.path.join(dp, f), out).replace(os.sep, '/'))
    extra = allf - listed - {'PUBLISH_MANIFEST.sha256'}
    if bad or extra: sys.exit('FAIL：清單不符 %d 檔、清單外檔案 %d 個（%s）' % (bad, len(extra), sorted(extra)[:3]))
    print('VERIFY PASS：雜湊相符、路徑安全、%d 檔與 PUBLISH_MANIFEST 逐檔一致' % len(listed))

def export_approvals(src, out):
    """產生可放入公開儲存庫的核准清單：只留 kind／key／status，刪除 basis／source_ref（內部依據與授權文件編號不外流）。"""
    import csv
    if os.path.exists(out): sys.exit('輸出檔已存在（不覆蓋）：' + out)
    rows = list(csv.DictReader(open(src, encoding='utf-8-sig', newline='')))
    with open(out, 'w', encoding='utf-8', newline='') as f:
        w = csv.writer(f, lineterminator='\n'); w.writerow(['kind', 'key', 'basis', 'source_ref', 'status'])
        for r in rows: w.writerow([r['kind'], r['key'], '', '', r['status']])
    print('已匯出 %d 列（不含依據與來源欄）→ %s' % (len(rows), out))

if __name__ == '__main__':
    ap = argparse.ArgumentParser(); sp = ap.add_subparsers(dest='cmd', required=True)
    a = sp.add_parser('pack'); a.add_argument('--candidate', required=True); a.add_argument('--out', required=True)
    b = sp.add_parser('verify'); b.add_argument('--zip', required=True); b.add_argument('--sha256', required=True); b.add_argument('--out', required=True)
    c = sp.add_parser('export-approvals'); c.add_argument('--src', required=True); c.add_argument('--out', required=True)
    x = ap.parse_args()
    if x.cmd == 'pack': pack(x.candidate, x.out)
    elif x.cmd == 'verify': verify(x.zip, x.sha256, x.out)
    else: export_approvals(x.src, x.out)
