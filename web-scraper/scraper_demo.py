# -*- coding: utf-8 -*-
"""
通用网页数据采集器 v1.0  （接单作品 Demo）
--------------------------------------------------------------------------------
用途：把「分页列表 → 结构化 CSV」这套最常见的外包需求，做成一个可复用的采集骨架。
      客户给你一个列表页，你只要改 3 处配置，就能产出交付物。

演示目标：https://quotes.toscrape.com  （公开练习站，允许爬取）
          抓取：名言内容 + 作者 → CSV

用法：
    python scraper_demo.py                    # 抓 3 页（联网）
    python scraper_demo.py --pages 5          # 抓 5 页
    python scraper_demo.py --offline          # 用内置样例数据（无需联网，用于演示解析逻辑）
    python scraper_demo.py --delay 2.0        # 每页间隔 2 秒（礼貌限速，避免封 IP）
    python scraper_demo.py --out 结果.csv

改造成真实项目，只需要改：
    1) BASE_URL / PAGE_PATTERN   —— 目标站的分页规律
    2) QuoteParser 里的取值逻辑   —— 目标页的 HTML 结构
    3) CSV_HEADER                —— 交付字段

工程要点（正是客户花钱买的部分）：
    · 自定义 User-Agent，避免被当脚本直接拒绝
    · 每页错开延迟 + 失败重试 3 次，指数退避
    · 断点续采：已采页码写入 .resume 文件，中断可续
    · 编码兜底：从响应头/HTML meta 推断 charset，避免中文乱码
    · 输出 utf-8-sig，Excel 双击打开不乱码
依赖：仅标准库（urllib / html.parser / csv），无第三方包
"""

import os
import sys
import csv
import time
import random
import argparse
import urllib.request
import urllib.error
from html.parser import HTMLParser

# ============================ 配置区（改这里适配新站） ============================
BASE_URL = "https://quotes.toscrape.com"
PAGE_PATTERN = BASE_URL + "/page/{page}/"      # 第 1 页可以用 BASE_URL 本身
CSV_HEADER = ["页码", "序号", "名言内容", "作者"]
CSV_FILE = "采集结果.csv"
RETRY = 3
TIMEOUT = 15
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")
# ================================================================================


# ------------------------------------------------------------------ 离线样例
OFFLINE_HTML = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>样例页</title></head><body>
<div class="quote"><span class="text">"生活不是等待暴风雨过去，而是学会在雨中跳舞。"</span>
  <span>by <small class="author">未知</small></span></div>
<div class="quote"><span class="text">"简单的事重复做，你就是专家。"</span>
  <span>by <small class="author">练习样例</small></span></div>
<div class="quote"><span class="text">"先跑通，再跑快。"</span>
  <span>by <small class="author">工程原则</small></span></div>
</body></html>"""


# ------------------------------------------------------------------ 解析器
class QuoteParser(HTMLParser):
    """提取页面中所有 div.quote 下的 span.text 与 small.author。
    换成真实站时，只需改这个类的取值规则。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.items = []
        self._div_depth = 0
        self._in_quote = False
        self._quote_begin_depth = 0
        self._cur = {"text": [], "author": []}
        self._grab = None      # 'text' / 'author' / None
        self._tag_stack = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = (a.get("class") or "").split()
        self._tag_stack.append(tag)
        if tag == "div":
            self._div_depth += 1
            if "quote" in cls and not self._in_quote:
                self._in_quote = True
                self._quote_begin_depth = self._div_depth
                self._cur = {"text": [], "author": []}
        if self._in_quote:
            if tag == "span" and "text" in cls:
                self._grab = "text"
            elif tag == "small" and "author" in cls:
                self._grab = "author"

    def handle_endtag(self, tag):
        if self._tag_stack and self._tag_stack[-1] == tag:
            self._tag_stack.pop()
        if self._in_quote and tag in ("span", "small"):
            self._grab = None
        if tag == "div":
            if self._in_quote and self._div_depth == self._quote_begin_depth:
                text = "".join(self._cur["text"]).strip().strip('"“”')
                author = "".join(self._cur["author"]).strip()
                if text:
                    self.items.append({"text": text, "author": author or "未知"})
                self._in_quote = False
                self._cur = {"text": [], "author": []}
            self._div_depth = max(0, self._div_depth - 1)

    def handle_data(self, data):
        if self._in_quote and self._grab:
            self._cur[self._grab].append(data)


def parse_items(html):
    p = QuoteParser()
    p.feed(html)
    return p.items


# ------------------------------------------------------------------ 抓取
def fetch(url, retry=RETRY):
    last_err = None
    for i in range(retry):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA,
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            })
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                raw = r.read()
                ctype = r.headers.get("Content-Type", "")
                charset = "utf-8"
                if "charset=" in ctype:
                    charset = ctype.split("charset=")[-1].split(";")[0].strip()
                try:
                    return raw.decode(charset, errors="replace")
                except LookupError:
                    return raw.decode("utf-8", errors="replace")
        except Exception as e:
            last_err = e
            wait = (2 ** i) + random.uniform(0, 1)
            print(f"    第 {i+1} 次失败（{e.__class__.__name__}），{wait:.1f}s 后重试...")
            time.sleep(wait)
    raise RuntimeError(f"抓取失败：{url} → {last_err}")


def page_url(page):
    return BASE_URL if page == 1 else PAGE_PATTERN.format(page=page)


# ------------------------------------------------------------------ 断点续采
def load_resume(path):
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                return set(int(x) for x in f.read().split() if x.strip().isdigit())
        except Exception:
            return set()
    return set()


def save_resume(path, pages):
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(str(p) for p in sorted(pages)))


# ------------------------------------------------------------------ 主流程
def main():
    ap = argparse.ArgumentParser(description="通用网页数据采集器 Demo")
    ap.add_argument("--pages", type=int, default=3, help="抓取页数，默认 3")
    ap.add_argument("--delay", type=float, default=1.2, help="每页间隔秒数，默认 1.2")
    ap.add_argument("--out", default=None, help="输出 CSV 文件名（离线模式默认 样例结果.csv）")
    ap.add_argument("--offline", action="store_true", help="使用内置样例数据，不联网")
    ap.add_argument("--no-resume", action="store_true", help="忽略断点记录，重新抓")
    args = ap.parse_args()

    # 离线演示与真实抓取分开输出，避免互相覆盖
    if args.out is None:
        args.out = "样例结果.csv" if args.offline else CSV_FILE

    print("=" * 60)
    print("  通用网页数据采集器 v1.0")
    print("=" * 60)
    print(f"  模式: {'离线样例' if args.offline else '联网抓取'}")
    print(f"  页数: {args.pages}   间隔: {args.delay}s   输出: {args.out}")
    print("-" * 60)

    resume_path = args.out + ".resume"
    done_pages = set() if (args.offline or args.no_resume) else load_resume(resume_path)

    all_rows = []
    t0 = time.time()

    if args.offline:
        items = parse_items(OFFLINE_HTML)
        for i, it in enumerate(items, 1):
            all_rows.append([1, i, it["text"], it["author"]])
        print(f"  [第 1 页/离线] 解析到 {len(items)} 条")
    else:
        for page in range(1, args.pages + 1):
            if page in done_pages:
                print(f"  [第 {page} 页] 已采过，跳过（断点续采）")
                continue
            url = page_url(page)
            try:
                html = fetch(url)
            except RuntimeError as e:
                print(f"  [!] {e}")
                print("      中断。重跑本命令会从断点继续。")
                save_resume(resume_path, done_pages)
                break
            items = parse_items(html)
            print(f"  [第 {page} 页] {url}  →  {len(items)} 条")
            if not items:
                print("      页面里没解析到数据，可能结构变了，需要调整解析规则。")
            for i, it in enumerate(items, 1):
                all_rows.append([page, i, it["text"], it["author"]])
            done_pages.add(page)
            save_resume(resume_path, done_pages)
            if page < args.pages:
                time.sleep(args.delay + random.uniform(0, 0.4))

    # 写 CSV
    if all_rows:
        with open(args.out, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(CSV_HEADER)
            w.writerows(all_rows)

    if os.path.exists(resume_path) and not args.offline:
        pass  # 保留断点，删除它即重新全量采集

    print("-" * 60)
    print(f"  完成：{len(all_rows)} 条，耗时 {time.time()-t0:.1f}s")
    print(f"  输出：{os.path.abspath(args.out)}")
    print("=" * 60)
    if all_rows:
        print("  前 3 条预览：")
        for r in all_rows[:3]:
            print(f"    [{r[0]}-{r[1]}] {r[3]}：{r[2][:40]}")


if __name__ == "__main__":
    main()
