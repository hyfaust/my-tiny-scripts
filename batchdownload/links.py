#!/usr/bin/env python3
# 用法: python3 links.py [-r] [-d] <页面URL> <后缀,逗号分隔> > links.txt
# 抓取页面内所有 href/src/data-* 链接，绝对化后按后缀过滤；-r 时递归遍历同站页面。
import argparse
import gzip
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from collections import deque
from urllib.parse import urldefrag, urljoin, urlparse

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36')
ACCEPT = ('text/html,application/xhtml+xml,application/xml;q=0.9,'
          'image/avif,image/webp,*/*;q=0.8')
BASE_HEADERS = {'User-Agent': UA, 'Accept': ACCEPT, 'Accept-Language': 'en-US,en;q=0.9'}
TIMEOUT = 30
CHUNK = 1 << 16
UNSAFE_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

ATTR_RE = re.compile(r'(?:href|src|data-[\w-]+)\s*=\s*["\']([^"\']+)["\']', re.I)
BASE_RE = re.compile(r'<base[^>]+href=["\']([^"\']+)', re.I)
CHARSET_RE = re.compile(r'charset=["\']?([\w.:-]+)', re.I)
PAGE_EXTS = ('.html', '.htm', '.xhtml', '.shtml', '.php', '.asp', '.aspx',
             '.jsp', '.jspx', '.cgi', '.pl', '.do', '.action')


def _decode(raw, ctype):
    """Decode a body; honour the header charset, then fall back to utf-8/gb18030."""
    if raw[:2] == b'\x1f\x8b':  # server ignored our lack of Accept-Encoding
        raw = gzip.decompress(raw)
    m = CHARSET_RE.search(ctype or '')
    encs = ([m.group(1)] if m else []) + ['utf-8', 'gb18030']
    for enc in encs:
        try:
            return raw.decode(enc, 'ignore')
        except LookupError:
            continue
    return raw.decode('utf-8', 'ignore')


def _fetch_curl(url, referer, exc):
    """Fallback for WAF fingerprints that reject urllib's TLS/HTTP2 signature."""
    curl = shutil.which('curl')
    if curl is None:
        raise RuntimeError(f'{url}: {exc} (curl not available for fallback)') from exc
    with tempfile.TemporaryDirectory() as td:
        hp, bp = os.path.join(td, 'head'), os.path.join(td, 'body')
        cmd = [curl, '-sS', '-L', '--compressed', '--max-time', str(TIMEOUT),
               '-A', UA, '-H', 'Accept: ' + ACCEPT,
               '-H', 'Accept-Language: ' + BASE_HEADERS['Accept-Language'],
               '-D', hp, '-o', bp]
        if referer:
            cmd += ['-H', 'Referer: ' + referer]
        cmd.append(url)
        proc = subprocess.run(cmd, capture_output=True)
        if proc.returncode != 0 or not os.path.exists(bp):
            err = proc.stderr.decode('utf-8', 'ignore').strip()
            raise RuntimeError(f'{url}: curl failed: {err or exc}')
        with open(hp, 'rb') as f:
            head = f.read().decode('utf-8', 'ignore')
        with open(bp, 'rb') as f:
            raw = f.read()
    # -L dumps one header block per hop; the last Content-Type is the final response.
    ctypes = [ln.split(':', 1)[1].strip() for ln in head.splitlines()
              if ln.lower().startswith('content-type:')]
    return _decode(raw, ctypes[-1] if ctypes else ''), (ctypes[-1] if ctypes else '')


def fetch(url, referer=None):
    """Return (body_text, content_type) for url."""
    headers = dict(BASE_HEADERS)
    if referer:
        headers['Referer'] = referer
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read()
            ctype = resp.headers.get('Content-Type', '')
        return _decode(raw, ctype), ctype
    except Exception as exc:
        return _fetch_curl(url, referer, exc)


def _download_curl(url, referer, dest):
    """Download fallback for WAF fingerprints that reject urllib's TLS signature."""
    curl = shutil.which('curl')
    if curl is None:
        raise RuntimeError('curl not available for download fallback')
    cmd = [curl, '-sS', '-f', '-L', '--compressed', '--max-time', '600', '-A', UA,
           '-H', 'Accept: */*',
           '-H', 'Accept-Language: ' + BASE_HEADERS['Accept-Language'],
           '-o', dest]
    if referer:
        cmd += ['-H', 'Referer: ' + referer]
    cmd.append(url)
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode('utf-8', 'ignore').strip() or 'curl error')


def download(url, referer, dest):
    """Stream url into dest; the .part file is renamed only after a full transfer."""
    tmp = dest + '.part'
    headers = dict(BASE_HEADERS, Accept='*/*')
    if referer:
        headers['Referer'] = referer
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp, open(tmp, 'wb') as f:
            while True:
                chunk = resp.read(CHUNK)
                if not chunk:
                    break
                f.write(chunk)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        try:
            _download_curl(url, referer, tmp)
        except Exception:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
    os.replace(tmp, dest)


def local_name(url, taken):
    """Derive a collision-free file name in the current directory for url."""
    name = UNSAFE_RE.sub('_', os.path.basename(urlparse(url).path)) or 'download'
    stem, ext = os.path.splitext(name)
    cand, i = name, 1
    while cand.lower() in taken:
        cand = f'{stem}-{i}{ext}'
        i += 1
    taken.add(cand.lower())
    return cand


def is_html(ctype, url):
    if re.search(r'text/html|application/xhtml', ctype or '', re.I):
        return True
    path = urlparse(url).path.lower()
    return path.endswith(PAGE_EXTS)


def looks_like_page(url):
    """Cheap pre-fetch filter: only queue URLs that may serve HTML."""
    path = urlparse(url).path.lower()
    return path.endswith('/') or path.endswith(PAGE_EXTS) or '.' not in path.rsplit('/', 1)[-1]


def extract(html, page_url):
    """Yield absolute, defragmented links found in html, resolved against <base>."""
    m = BASE_RE.search(html)
    base = urljoin(page_url, m.group(1)) if m else page_url
    for m in ATTR_RE.finditer(html):
        yield urldefrag(urljoin(base, m.group(1).strip()))[0]


DESCRIPTION = """\
Collect absolute links (href/src/data-*) from a page and filter them by file
extension. Recursive mode crawls the same site breadth-first; download mode
saves every match into the current directory.
"""

EPILOG = """\
examples:
  links.py https://example.com/downloads zip,rar > links.txt
      print every .zip/.rar link found on a single page
  links.py -r --max-depth 3 https://example.com zip,rar,7z
      crawl to depth 3 and print matches without saving
  links.py -r -d https://example.com zip
      crawl the whole site and download every .zip

output:
  matches go to stdout, one absolute URL per line; progress and errors go to
  stderr, so `> links.txt` stays clean.

networking:
  urllib is tried first with browser-like headers; on 403/406, timeout or a
  rejected TLS fingerprint it falls back to curl (if installed).

limits:
  recursive mode stays on the start URL's host, visits each URL at most once
  and honours --max-depth and --max-pages.
"""


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog='links.py',
        add_help=False,
        description=DESCRIPTION,
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('-h', '--help', action='help',
                    help='show this help message and exit')
    ap.add_argument('url', help='page URL to start from (http:// or https://)')
    ap.add_argument('exts',
                    help='comma separated extensions to collect, e.g. zip,rar,7z; '
                         'a leading dot is optional and case is ignored')
    ap.add_argument('-r', '--recursive', action='store_true',
                    help='crawl the same-host pages breadth-first and collect '
                         'matches from all of them (default: only the given page)')
    ap.add_argument('-d', '--download', action='store_true',
                    help='download every match into the current directory; name '
                         'clashes get a -1/-2 suffix and the URL is still printed')
    ap.add_argument('--max-depth', type=int, default=5,
                    help='recursive mode: how many links deep to follow from the '
                         'start page (default: 5)')
    ap.add_argument('--max-pages', type=int, default=None,
                    help='recursive mode: stop after fetching this many pages '
                         '(default: unlimited)')
    args = ap.parse_args(argv)

    exts = tuple('.' + e.strip().lstrip('.').lower()
                 for e in args.exts.split(',') if e.strip())
    if not exts:
        ap.error('no extensions given')

    start = urldefrag(args.url)[0]
    host = urlparse(start).netloc
    printed = set()
    visited = set()
    taken = set()
    pages = 0
    queue = deque([(start, 0, None)])

    while queue:
        url, depth, referer = queue.popleft()
        if url in visited:
            continue
        visited.add(url)
        if args.recursive:
            if args.max_pages is not None and pages >= args.max_pages:
                break
            pages += 1
        try:
            html, ctype = fetch(url, referer)
        except Exception as exc:
            print(f'warning: {exc}', file=sys.stderr)
            continue
        if args.recursive and not is_html(ctype, url):
            continue
        for u in extract(html, url):
            p = urlparse(u)
            if p.scheme not in ('http', 'https'):
                continue
            if p.path.lower().endswith(exts):
                if u not in printed:
                    printed.add(u)
                    print(u)
                    if args.download:
                        dest = local_name(u, taken)
                        try:
                            download(u, url, dest)
                            print(f'saved: {dest}', file=sys.stderr)
                        except Exception as exc:
                            print(f'warning: download failed {u}: {exc}', file=sys.stderr)
            elif (args.recursive and depth < args.max_depth
                  and p.netloc == host and looks_like_page(u) and u not in visited):
                queue.append((u, depth + 1, url))
    return 0


if __name__ == '__main__':
    sys.exit(main())