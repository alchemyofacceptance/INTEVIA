"""Page a reader's admitted rows and preserve the other lists in the address."""
from urllib.parse import urlencode

SIZES = (10, 20, 50, 100, 200)


def page_list(rows, query, *, page_key, size_key, anchor, label):
    total = len(rows)
    sizes = [10]
    if total > 10:
        sizes.extend(size for size in SIZES[1:] if size <= total)
        sizes.append("all")

    raw_size = query.get(size_key, "10")
    raw_page = query.get(page_key, "1").strip().removeprefix("+").lstrip("0")
    size = next((n for n in sizes if str(n) == raw_size), 10)
    limit = total if size == "all" else size
    pages = max(1, (total + limit - 1) // limit)
    valid_digits = raw_page.isascii() and raw_page.isdecimal() and len(raw_page) <= len(str(pages))
    page = int(raw_page) if valid_digits else 0
    if raw_size != str(size) or not 1 <= page <= pages:
        page, size, limit = 1, 10, 10
        pages = max(1, (total + size - 1) // size)

    pairs = query.lists() if hasattr(query, "lists") else ((key, [value]) for key, value in query.items())
    retained = [(key, value) for key, values in pairs if key not in (page_key, size_key) for value in values]
    start = (page - 1) * limit
    links = {}
    for name, target in (("newer", page - 1), ("older", page + 1)):
        if 1 <= target <= pages:
            params = urlencode([*retained, (size_key, size), (page_key, target)])
            links[name] = f"?{params}#{anchor}"
    return dict(rows=rows[start:start + limit], total=total, start=start, size=size, sizes=sizes,
                page=page, pages=pages, retained=retained, size_key=size_key, page_key=page_key,
                anchor=anchor, label=label, **links)
