#!/usr/bin/env python3
"""Fill missing Open Graph / Twitter / robots tags from each page's own <title>, description and canonical,
add a WebApplication JSON-LD block to each tool page that has no JSON-LD,
then rebuild sitemap.xml from the indexable pages (legal pages and ads.html stay out of it).
<lastmod> moves only when a page's title, description or visible text changed. Idempotent: existing tags are left alone.
Usage: python3 tools/seo_build.py"""
import datetime, html, json, pathlib, re, subprocess

root = pathlib.Path(__file__).resolve().parent.parent
BASE = 'https://hwemo-chung.github.io/'
SKIP_DIRS = {'.git', '.omo', '.playwright-cli', '.playwright-mcp', '.claude', 'node_modules', 'lumos-fireworks', 'assets'}
NOINDEX = {'404.html', 'hotlauncher.html', 'hot-launcher/index.html', 'HotLauncher/index.html',
           'google91df428475f19f42.html', }
# Same pattern as site_check.py. Legal pages keep whatever robots tag they have.
LEGAL = re.compile(r'^(pp|tokushoho|[a-z]+-privacy)\.html$')
# Indexable, but not worth a crawl request.
NO_SITEMAP = {'ads.html'}
ROBOTS = 'index, follow, max-image-preview:large'
MEDIA, UTIL = 'MultimediaApplication', 'UtilitiesApplication'
# tools/ORDER group -> schema.org applicationCategory. A new group fails here until it is given one.
CATEGORY = {'사진': MEDIA, '집·상품 사진': MEDIA, '영상': MEDIA, '소리': MEDIA, '자막': MEDIA, '문서': UTIL, '웹·개발': UTIL}


def og_image(rel):
    if rel.startswith('tools/'):
        return BASE + 'assets/og-tools.png'
    if rel.startswith('hot-launcher'):
        return BASE + 'assets/hot-launcher-og.png'
    return BASE + 'assets/og-lumos.png'


def url_of(rel):
    return BASE + (rel[:-len('index.html')] if rel.endswith('index.html') else rel)


def git(*args):
    return subprocess.run(['git', *args], cwd=root, capture_output=True, text=True).stdout


def content(src):
    """Title, description and visible text. Tags, scripts and styles are not content."""
    head = re.findall(r'<title>([^<]+)</title>|<meta name="description" content="([^"]+)"', src.split('</head>')[0])
    body = re.sub(r'(?s)<(script|style)\b.*?</\1>|<!--.*?-->|<[^>]+>', ' ', src.partition('</head>')[2])
    return ' '.join((' '.join(a + b for a, b in head) + ' ' + html.unescape(body)).split())


# The last committed sitemap holds the date each page's content last changed.
sitemap_rev = git('log', '-1', '--format=%H', '--', 'sitemap.xml').strip()
published = dict(re.findall(r'<loc>([^<]+)</loc>\s*<lastmod>([^<]+)</lastmod>', git('show', f'{sitemap_rev}:sitemap.xml')))


def lastmod(rel, url, src):
    now = content(src)
    if url in published and content(git('show', f'{sitemap_rev}:{rel}')) == now:
        return published[url]
    if content(git('show', f'HEAD:{rel}')) == now:
        return git('log', '-1', '--format=%cs', '--', rel).strip()
    return datetime.date.today().isoformat()  # not committed yet: published today


category, group = {}, None
for line in (root / 'tools' / 'ORDER').read_text(encoding='utf-8').splitlines():
    line = line.strip()
    if line.startswith('#'):
        group = line.lstrip('# ')
    elif line:
        category[line] = CATEGORY[group]

urls = []
for p in sorted(root.rglob('*.html')):
    rel = p.relative_to(root).as_posix()
    if any(part in SKIP_DIRS for part in p.relative_to(root).parts) or rel in NOINDEX:
        continue
    src = p.read_text(encoding='utf-8')
    head, sep, rest = src.partition('</head>')
    if not sep or 'name="robots" content="noindex' in head:
        continue
    canonical = re.search(r'<link rel="canonical" href="([^"]+)"', head)
    title = re.search(r'<title>([^<]+)</title>', head)
    desc = re.search(r'<meta name="description" content="([^"]+)"', head)
    if canonical and canonical.group(1) != url_of(rel):
        continue  # the page names another URL as the one to index
    if canonical and not LEGAL.match(rel) and rel not in NO_SITEMAP:
        urls.append((canonical.group(1), lastmod(rel, canonical.group(1), src)))
    if not (canonical and title and desc):
        continue
    t, d, u = html.unescape(title.group(1)), html.unescape(desc.group(1)), canonical.group(1)
    tags = {
        'property="og:type"': f'<meta property="og:type" content="website">',
        'property="og:site_name"': '<meta property="og:site_name" content="Lumos">',
        'property="og:title"': f'<meta property="og:title" content="{html.escape(t)}">',
        'property="og:description"': f'<meta property="og:description" content="{html.escape(d)}">',
        'property="og:url"': f'<meta property="og:url" content="{u}">',
        'property="og:image"': f'<meta property="og:image" content="{og_image(rel)}">',
        'name="twitter:card"': '<meta name="twitter:card" content="summary_large_image">',
    }
    if not LEGAL.match(rel):
        head = head.replace('<meta name="robots" content="index, follow"', f'<meta name="robots" content="{ROBOTS}"')
        tags['name="robots"'] = f'<meta name="robots" content="{ROBOTS}">'
    tool = re.fullmatch(r'tools/([^/]+)/index\.html', rel)
    if tool:
        # No offers: the tool pages do not state a price.
        ld = {'@context': 'https://schema.org', '@type': 'WebApplication', 'name': t.split(' | ')[0], 'url': u,
              'description': d, 'applicationCategory': category[tool.group(1)]}
        tags['application/ld+json'] = ('<script type="application/ld+json">'
                                       + json.dumps(ld, ensure_ascii=False).replace('</', '<\\/') + '</script>')
    add = [tag for key, tag in tags.items() if key not in head]
    if add:
        indent = re.search(r'\n([ \t]*)<link rel="canonical"', head)
        pad = indent.group(1) if indent else ''
        head = head.rstrip() + '\n' + '\n'.join(pad + a for a in add) + '\n'
    if head + sep + rest != src:
        p.write_text(head + sep + rest, encoding='utf-8')

seen, rows = set(), []
for u, d in sorted(urls, key=lambda x: (x[0] != BASE, x[0])):
    if u in seen:
        continue
    seen.add(u)
    rows.append(f'  <url>\n    <loc>{u}</loc>\n    <lastmod>{d}</lastmod>\n  </url>')
(root / 'sitemap.xml').write_text('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                                  + '\n'.join(rows) + '\n</urlset>\n', encoding='utf-8')
print(len(rows), 'urls in sitemap')
