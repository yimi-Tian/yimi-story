#!/usr/bin/env python3
"""V1-RELEASE-TEST：發布前「獨立驗證」。核准資格只來自『可信任來源』（儲存庫預設分支上的 control/），絕不來自待驗證的 ZIP。
用法：
  python release/verify_release.py --zip <site.zip> --tag <版本標籤> --sha256 <人工輸入的雜湊> --control-dir <control 資料夾> --out <解壓資料夾> [--require-entry platform.html=v1/index.html] [--gate release/gate.py --allowlist release/public-allowlist.txt]
任一檢查失敗 → 非 0 結束，且**不產生可部署的解壓資料夾**（失敗時會刪除）。不連網、不推送、不部署。
可信任來源（control/）：
  approved-releases.csv  欄位：tag,zip_name,zip_sha256,manifest_sha256,approvals_sha256,file_count,approved_by,approved_date,status
  public-approvals.csv   公開核准清單（由 pack_release.py export-approvals 匯出）
"""
import argparse, csv, hashlib, os, shutil, subprocess, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pack_release as P

def fail(msg, out=None):
    if out and os.path.isdir(out): shutil.rmtree(out, ignore_errors=True)
    print('VERIFY-RELEASE FAIL：' + msg); sys.exit(1)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--zip', required=True); ap.add_argument('--tag', required=True); ap.add_argument('--sha256', required=True)
    ap.add_argument('--control-dir', required=True); ap.add_argument('--out', required=True)
    ap.add_argument('--require-entry', action='append', default=[], help='永久相容入口，格式 入口檔=導向目標（例：platform.html=v1/index.html）；缺少、未導向或目標不存在即失敗')
    ap.add_argument('--gate', default=None); ap.add_argument('--allowlist', default=None)
    a = ap.parse_args()
    if os.path.exists(a.out): fail('解壓資料夾已存在（不覆蓋、不刪除）：' + a.out)
    led = os.path.join(a.control_dir, 'approved-releases.csv'); apr = os.path.join(a.control_dir, 'public-approvals.csv')
    if not os.path.isfile(led) or not os.path.isfile(apr): fail('缺少可信任來源（control/approved-releases.csv 或 public-approvals.csv）')
    rows = [r for r in csv.DictReader(open(led, encoding='utf-8-sig', newline='')) if r.get('tag') == a.tag]
    if len(rows) != 1: fail('版本標籤 %s 不在核准紀錄中（未經核准的發布版本）' % a.tag)
    row = rows[0]
    if row.get('status', '').strip().lower() != 'approved': fail('版本 %s 的核准狀態不是 approved' % a.tag)
    if os.path.basename(a.zip) != row['zip_name']: fail('ZIP 檔名 %s 與核准紀錄 %s 不符' % (os.path.basename(a.zip), row['zip_name']))
    zsha = P.sha256_file(a.zip)
    if a.sha256.strip().lower() != row['zip_sha256'].lower(): fail('人工輸入的雜湊與核准紀錄不符')
    if zsha.lower() != row['zip_sha256'].lower(): fail('ZIP 實際雜湊 %s 與核准紀錄不符' % zsha)
    if P.sha256_file(apr).lower() != row['approvals_sha256'].lower(): fail('公開核准清單的雜湊與核准紀錄不符（核准清單遭竄改或未隨版本核准）')
    try: P.verify(a.zip, row['zip_sha256'], a.out)
    except SystemExit as e: fail(str(e.code) if e.code else 'ZIP 驗證失敗', a.out)
    man = os.path.join(a.out, 'PUBLISH_MANIFEST.sha256')
    if P.sha256_file(man).lower() != row['manifest_sha256'].lower(): fail('PUBLISH_MANIFEST 雜湊與核准紀錄不符（Manifest 不符）', a.out)
    n = sum(1 for _ in open(man, encoding='utf-8') if _.strip()) + 1
    if str(n) != str(row['file_count']).strip(): fail('檔案數 %d 與核准紀錄 %s 不符' % (n, row['file_count']), a.out)
    for spec in a.require_entry:
        ent, _, tgt = spec.partition('=')
        ep = os.path.join(a.out, ent)
        if not os.path.isfile(ep): fail('永久入口 %s 不存在（QR Code 相容入口不得消失）' % ent, a.out)
        if tgt and tgt not in open(ep, encoding='utf-8', errors='replace').read(): fail('永久入口 %s 未導向 %s' % (ent, tgt), a.out)
        if tgt and not os.path.isfile(os.path.join(a.out, tgt)): fail('永久入口 %s 的導向目標 %s 不存在（會 404）' % (ent, tgt), a.out)
    if a.gate:
        cmd = [sys.executable, a.gate, '--candidate', a.out, '--approvals', apr] + (['--allowlist', a.allowlist] if a.allowlist else [])
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0: fail('公開版安全閘門未通過：' + (r.stdout + r.stderr).strip().splitlines()[-1][:200], a.out)
    print('VERIFY-RELEASE PASS：%s／%d 檔／ZIP %s' % (a.tag, n, zsha))

if __name__ == '__main__': main()
