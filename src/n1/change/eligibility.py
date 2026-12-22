"""変更カードの適格判定と、影響集合（変更キー・維持キー）の確認（設計 §2.2、G2-ELIG-C2/C1/C6）。

適格の 4 条件（設計 §2.2）
- (i)   予告する領域内：カードの教員判断（i_in_announced_area）をそのまま使う。
- (ii)  教員台帳と 1 辺以上関連：カードの edges が空でなく、全 ID が台帳にあり、
        要件と AC の辺（AC の requirement がその要件）を 1 つ以上含み、台帳の変更キーと一致する。
- (iii) 公開 API を保って主な責務 1〜2 箇所：責務が 1〜2 件で count と一致する。
- (iv)  F2P・P2P・YES/NO 両問の参照鍵・口頭バリアント：各フラグが真で、YES/NO の
        変異テンプレートがマニフェストにあり、そのカードの変更キーの AC を対象にしている。
カード側のフラグ（ok・eligible）が偽なら、計算が真でも適格にしない。
自動採択は事前固定順（カードの order。C2→C1→C6）で適格な最初の 1 件。
"""

from __future__ import annotations

from typing import Any, Mapping

from n1.change.materials import CARD_IDS


def _ledger_ids(ledger: Mapping[str, Any]) -> tuple[dict[str, dict], dict[str, dict]]:
    reqs = {r["id"]: r for r in ledger.get("requirements", [])}
    acs = {a["id"]: a for a in ledger.get("acceptance_criteria", [])}
    return reqs, acs


def ledger_keys(ledger: Mapping[str, Any], card: str) -> dict:
    """台帳のカードごとの鍵（変更キー・維持キー・提示した選択肢の全集合）。"""
    entry = (ledger.get("cards") or {}).get(card)
    if not isinstance(entry, Mapping):
        raise ValueError(f"台帳にカードがない: {card}")
    return {
        "change_keys": list(entry["change_keys"]),
        "keep_keys": list(entry["keep_keys"]),
        "options_presented": list(entry["options_presented"]),
    }


def _check_ii(card: Mapping, ledger: Mapping) -> bool:
    flag = card.get("eligibility", {}).get("ii_ledger_edge", {})
    edges = list(flag.get("edges") or [])
    reqs, acs = _ledger_ids(ledger)
    if not flag.get("ok") or not edges:
        return False
    if any(e not in reqs and e not in acs for e in edges):
        return False
    has_edge = any(acs[a].get("requirement") == r for r in edges if r in reqs for a in edges if a in acs)
    keys = ledger_keys(ledger, card["card_id"])
    return has_edge and set(edges) == set(keys["change_keys"])


def _check_iii(card: Mapping) -> bool:
    flag = card.get("eligibility", {}).get("iii_public_api_kept_responsibilities", {})
    resp = flag.get("responsibilities") or []
    return bool(flag.get("ok")) and 1 <= len(resp) <= 2 and flag.get("count") == len(resp) and len(set(resp)) == len(resp)


def _check_iv(card: Mapping, ledger: Mapping, templates: Mapping[str, Mapping]) -> bool:
    flag = card.get("eligibility", {}).get("iv_keys_and_pairs", {})
    if not (flag.get("f2p") is True and flag.get("p2p") is True and flag.get("oral_variants") is True):
        return False
    template = templates.get(flag.get("yes_no_pair") or "")
    if template is None:
        return False
    keys = ledger_keys(ledger, card["card_id"])
    return template.get("card") == card["card_id"] and template.get("ac_id") in keys["change_keys"]


def evaluate(card: Mapping, ledger: Mapping, templates: Mapping[str, Mapping]) -> dict:
    """カード 1 枚の適格判定 {i, ii, iii, iv, eligible}。"""
    elig = card.get("eligibility", {})
    result = {
        "i": elig.get("i_in_announced_area") is True,
        "ii": _check_ii(card, ledger),
        "iii": _check_iii(card),
        "iv": _check_iv(card, ledger, templates),
    }
    keys = ledger_keys(ledger, card["card_id"])
    disjoint = not (set(keys["change_keys"]) & set(keys["keep_keys"]))
    result["eligible"] = all(result.values()) and disjoint and elig.get("eligible") is True
    return result


def selection_order(cards: Mapping[str, Mapping]) -> list[str]:
    """事前固定順（カードの order の昇順）。"""
    return [c["card_id"] for c in sorted(cards.values(), key=lambda c: c["order"])]


def select_card(cards: Mapping[str, Mapping], ledger: Mapping, templates: Mapping[str, Mapping]) -> str | None:
    """適格な最初の 1 件。0 件なら None（教材不備。設計 §2.2）。"""
    for card_id in selection_order(cards):
        if evaluate(cards[card_id], ledger, templates)["eligible"]:
            return card_id
    return None


def eligibility_case(card_id: str, cards: Mapping[str, Mapping], ledger: Mapping, templates: Mapping[str, Mapping]) -> dict:
    """G2-ELIG-<card> と同じ形の判定結果。"""
    if card_id not in CARD_IDS or card_id not in cards:
        raise ValueError(f"未知のカード: {card_id}")
    card = cards[card_id]
    keys = ledger_keys(ledger, card_id)
    elig = card.get("eligibility", {})
    selected = select_card(cards, ledger, templates)
    return {
        "case_id": f"G2-ELIG-{card_id}",
        "kind": "eligibility_change_set",
        "answer_key_version": ledger.get("answer_key_version"),
        "card": card_id,
        "eligibility": evaluate(card, ledger, templates),
        "ledger_edges": list(elig.get("ii_ledger_edge", {}).get("edges") or []),
        "responsibilities": list(elig.get("iii_public_api_kept_responsibilities", {}).get("responsibilities") or []),
        "yes_no_pair_template": elig.get("iv_keys_and_pairs", {}).get("yes_no_pair"),
        "change_keys": sorted(keys["change_keys"]),
        "keep_keys": sorted(keys["keep_keys"]),
        "keys_disjoint": not (set(keys["change_keys"]) & set(keys["keep_keys"])),
        "options_presented": keys["options_presented"],
        "selection_order": selection_order(cards),
        "selected_card": selected,
        "this_card_selected": selected == card_id,
    }
