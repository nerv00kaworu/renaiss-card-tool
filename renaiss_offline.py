#!/usr/bin/env python3
import argparse
import json
import math
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

API_BASE = "https://www.renaiss.xyz/api/trpc/collectible.list"


@dataclass
class Card:
    serial: int
    grade: str
    ask_usd: Optional[float]
    fmv_usd: Optional[float]
    name: str
    token_id: str

    @property
    def listed(self) -> bool:
        return self.ask_usd is not None

    @property
    def profit_usd(self) -> Optional[float]:
        if self.ask_usd is None or self.fmv_usd is None:
            return None
        return self.fmv_usd - self.ask_usd

    @property
    def profit_pct(self) -> Optional[float]:
        if self.ask_usd is None or self.fmv_usd is None or self.ask_usd <= 0:
            return None
        return (self.fmv_usd - self.ask_usd) / self.ask_usd * 100.0

    @property
    def url(self) -> str:
        return f"https://www.renaiss.xyz/card/{self.token_id}"


def trpc_query(limit: int, offset: int) -> List[Dict[str, Any]]:
    payload = {
        "0": {
            "json": {
                "limit": limit,
                "offset": offset,
                "search": None,
                "sortBy": "listDate",
                "sortOrder": "desc",
                "categoryFilter": None,
                "listedOnly": False,
                "characterFilter": "",
                "languageFilter": "",
                "gradingCompanyFilter": "",
                "gradeFilter": "",
                "yearRange": "",
                "priceRangeFilter": "",
            },
            "meta": {
                "values": {
                    "search": ["undefined"],
                    "categoryFilter": ["undefined"],
                    "listedOnly": ["undefined"],
                }
            },
        }
    }
    url = f"{API_BASE}?batch=1&input={urllib.parse.quote(json.dumps(payload))}"
    with urllib.request.urlopen(url, timeout=30) as r:
        data = json.loads(r.read().decode("utf-8"))
    if not isinstance(data, list) or not data or "result" not in data[0]:
        return []
    return data[0]["result"]["data"]["json"].get("collection", [])


def parse_card(raw: Dict[str, Any]) -> Optional[Card]:
    serial = None
    grade = ""
    for attr in raw.get("attributes", []):
        if attr.get("trait") == "Serial":
            v = str(attr.get("value", ""))
            if v.startswith("PSA"):
                try:
                    serial = int(v.replace("PSA", "").strip())
                except ValueError:
                    pass
        elif attr.get("trait") == "Grade":
            grade = str(attr.get("value", "")).strip()

    if serial is None:
        return None

    ask_raw = str(raw.get("askPriceInUSDT", ""))
    ask_usd = None
    if ask_raw and not ask_raw.startswith("NO-"):
        try:
            ask_usd = int(ask_raw) / 1e18
        except ValueError:
            ask_usd = None

    fmv_usd = None
    fmv_raw = raw.get("fmvPriceInUSD")
    if fmv_raw not in (None, ""):
        try:
            fmv_usd = int(str(fmv_raw)) / 100.0
        except ValueError:
            fmv_usd = None

    return Card(
        serial=serial,
        grade=grade,
        ask_usd=ask_usd,
        fmv_usd=fmv_usd,
        name=str(raw.get("name", "")).strip(),
        token_id=str(raw.get("tokenId", "")).strip(),
    )


def fetch_all(max_pages: int = 100) -> List[Card]:
    all_cards: List[Card] = []
    offset = 0
    limit = 100
    for _ in range(max_pages):
        batch = trpc_query(limit=limit, offset=offset)
        if not batch:
            break
        for raw in batch:
            c = parse_card(raw)
            if c:
                all_cards.append(c)
        if len(batch) < limit:
            break
        offset += limit
    return all_cards


def filter_cards(cards: List[Card], args) -> List[Card]:
    out = []
    for c in cards:
        if args.listed == "listed" and not c.listed:
            continue
        if args.listed == "unlisted" and c.listed:
            continue

        if args.grade and args.grade.lower() not in c.grade.lower():
            continue

        if args.max_ask is not None:
            if c.ask_usd is None or c.ask_usd > args.max_ask:
                continue

        if args.max_fmv is not None:
            if c.fmv_usd is None or c.fmv_usd > args.max_fmv:
                continue

        if args.min_profit is not None:
            p = c.profit_usd
            if p is None or p < args.min_profit:
                continue

        if args.min_profit_pct is not None:
            p = c.profit_pct
            if p is None or p < args.min_profit_pct:
                continue

        out.append(c)
    return out


def strict_groups(cards: List[Card], group_size: int) -> List[List[Card]]:
    by_serial = {}
    for c in cards:
        by_serial.setdefault(c.serial, []).append(c)

    serials = sorted(by_serial.keys())
    groups: List[List[Card]] = []
    i = 0
    while i < len(serials):
        j = i + 1
        while j < len(serials) and serials[j] - serials[j - 1] == 1:
            j += 1
        run = serials[i:j]
        if len(run) >= group_size:
            for start in range(0, len(run) - group_size + 1):
                chunk = run[start : start + group_size]
                groups.append([by_serial[s][0] for s in chunk])
        i = j
    return groups


def fmt(v: Optional[float]) -> str:
    if v is None:
        return "N/A"
    return f"${v:.2f}"


def main():
    ap = argparse.ArgumentParser(description="Renaiss offline query (no LLM)")
    ap.add_argument("--listed", choices=["all", "listed", "unlisted"], default="listed")
    ap.add_argument("--grade", help="Filter grade text, e.g. '10' or 'Gem Mint'")
    ap.add_argument("--max-ask", type=float, help="Max ask/listed price (USD)")
    ap.add_argument("--max-fmv", type=float, help="Max FMV price (USD)")
    ap.add_argument("--min-profit", type=float, help="Min profit USD: FMV-Ask")
    ap.add_argument("--min-profit-pct", type=float, help="Min profit %%: (FMV-Ask)/Ask*100")
    ap.add_argument("--group-size", type=int, choices=[2, 3], default=3)
    ap.add_argument("--strict", action="store_true", help="Find strict consecutive serial groups")
    ap.add_argument("--limit-print", type=int, default=30)
    args = ap.parse_args()

    cards = fetch_all()
    cards = filter_cards(cards, args)

    print(f"Cards after filter: {len(cards)}")

    if args.strict:
        groups = strict_groups(cards, args.group_size)
        print(f"Strict groups(size={args.group_size}): {len(groups)}")
        for idx, g in enumerate(groups[: args.limit_print], 1):
            total_ask = sum((c.ask_usd or 0.0) for c in g)
            print(f"\n[{idx}] PSA {g[0].serial} ~ {g[-1].serial} | total ask {fmt(total_ask)}")
            for c in g:
                print(
                    f"  PSA{c.serial} | grade={c.grade or 'N/A'} | ask={fmt(c.ask_usd)} | fmv={fmt(c.fmv_usd)} | profit={fmt(c.profit_usd)} ({'N/A' if c.profit_pct is None else f'{c.profit_pct:.2f}%'} )"
                )
                print(f"    {c.url}")
    else:
        for c in cards[: args.limit_print]:
            print(
                f"PSA{c.serial} | grade={c.grade or 'N/A'} | listed={c.listed} | ask={fmt(c.ask_usd)} | fmv={fmt(c.fmv_usd)} | profit={fmt(c.profit_usd)} ({'N/A' if c.profit_pct is None else f'{c.profit_pct:.2f}%'} )"
            )
            print(f"  {c.url}")


if __name__ == "__main__":
    main()
