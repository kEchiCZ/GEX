"""GEX Levels (SPEC 4.2): zero-gamma flip, call/put wall, centroid (HVL).

- Flip: kumulativní NetGEX od nejnižšího striku, nulový průchod lineárně
  interpolovaný mezi sousedními strikes. Pokud kumulativní řada nulou
  neprojde (celý profil kladný/záporný), flip neexistuje → None.
  Při více průchodech se bere ten nejblíž spotu.
- Call Wall: argmax NetGEX(K) pro K > spot; Put Wall: argmin pro K < spot.
- Sekundární zdi (ADR-0008, #92): druhé nejsilnější LOKÁLNÍ maximum téže
  strany se sílou >= SECONDARY_WALL_RATIO × primární — dvě rovnocenné
  koncentrace, mezi kterými primární zeď minutu po minutě přeskakuje.
- Dominance zdi (ADR-0010, #223): podíl síly zdi na součtu kladné síly
  celé strany (0–1]. Argmax existuje i nad plochým profilem — dominance
  odlišuje skutečnou koncentraci od šumu (plochý profil ~1/N).
- Centroid (HVL): Σ(K·|NetGEX|) / Σ|NetGEX|.
- Obálka (#1940): nejnižší a nejvyšší strike profilu. Flip i zdi existují jen
  uvnitř ní, takže zeď nebo flip u jejího okraje může být největší jen proto,
  že obálka useknula striky za ním. Značku „u okraje“ kreslí UI.
"""

import itertools
from collections.abc import Mapping
from dataclasses import dataclass, field

# Sekundární zeď se hlásí, jen když má aspoň tento podíl síly primární —
# slabší koncentrace nejsou „rovnocenná zeď", jen šum (ADR-0008)
SECONDARY_WALL_RATIO = 0.7


@dataclass(frozen=True)
class GexLevels:
    """Levels jednoho snapshotu; None = úroveň v daném profilu neexistuje."""

    flip: float | None
    call_wall: float | None
    put_wall: float | None
    centroid: float | None
    total_gex: float
    # Sekundární zdi (ADR-0008) — kw_only kvůli zpětné kompatibilitě konstrukce
    call_wall_2: float | None = field(default=None, kw_only=True)
    put_wall_2: float | None = field(default=None, kw_only=True)
    # Dominance zdí (ADR-0010, #223) — podíl na kladné síle strany, None = zeď není
    call_wall_dom: float | None = field(default=None, kw_only=True)
    put_wall_dom: float | None = field(default=None, kw_only=True)
    call_wall_2_dom: float | None = field(default=None, kw_only=True)
    put_wall_2_dom: float | None = field(default=None, kw_only=True)
    # Obálka striků profilu (#1940) — None = prázdný profil
    band_lo: float | None = field(default=None, kw_only=True)
    band_hi: float | None = field(default=None, kw_only=True)


def compute_levels(net_by_strike: Mapping[float, float], spot: float) -> GexLevels:
    """Spočte levels z NetGEX profilu (výstup GexResult.net_by_strike)."""
    strikes = sorted(net_by_strike)
    nets = [net_by_strike[strike] for strike in strikes]
    call_wall = _call_wall(net_by_strike, spot)
    put_wall = _put_wall(net_by_strike, spot)
    call_wall_2 = _secondary_wall(net_by_strike, spot, call_wall, side="call")
    put_wall_2 = _secondary_wall(net_by_strike, spot, put_wall, side="put")
    call_region = _side_strengths(net_by_strike, spot, side="call")
    put_region = _side_strengths(net_by_strike, spot, side="put")
    return GexLevels(
        flip=_flip(strikes, nets, spot),
        call_wall=call_wall,
        put_wall=put_wall,
        centroid=_centroid(net_by_strike),
        total_gex=sum(nets),
        call_wall_2=call_wall_2,
        put_wall_2=put_wall_2,
        call_wall_dom=_dominance(call_region, call_wall),
        put_wall_dom=_dominance(put_region, put_wall),
        call_wall_2_dom=_dominance(call_region, call_wall_2),
        put_wall_2_dom=_dominance(put_region, put_wall_2),
        band_lo=strikes[0] if strikes else None,
        band_hi=strikes[-1] if strikes else None,
    )


def _flip(strikes: list[float], nets: list[float], spot: float) -> float | None:
    if not strikes:
        return None
    cumulative = list(itertools.accumulate(nets))
    # Vodicí nuly NEJSOU průchod: okrajové strikes pásma bývají prázdné, takže
    # kumulativní řada začíná na nule — starý kód to bral jako nulový průchod
    # a flip pak skákal na okraj pásma (#197). Průchody se hledají až od první
    # nenulové hodnoty; celý nulový profil flip nemá.
    first_nonzero = next((i for i, value in enumerate(cumulative) if value != 0.0), None)
    if first_nonzero is None:
        return None
    crossings: list[float] = []
    for i in range(first_nonzero, len(strikes) - 1):
        c1, c2 = cumulative[i], cumulative[i + 1]
        if c1 == 0.0:
            crossings.append(strikes[i])
        elif (c1 < 0.0 < c2) or (c2 < 0.0 < c1):
            k1, k2 = strikes[i], strikes[i + 1]
            crossings.append(k1 + (0.0 - c1) * (k2 - k1) / (c2 - c1))
    if cumulative[-1] == 0.0 and len(strikes) - 1 > first_nonzero:
        crossings.append(strikes[-1])
    if not crossings:
        return None
    return min(crossings, key=lambda strike: abs(strike - spot))


def _call_wall(net_by_strike: Mapping[float, float], spot: float) -> float | None:
    above = {strike: net for strike, net in net_by_strike.items() if strike > spot}
    if not above:
        return None
    return max(above, key=lambda strike: above[strike])


def _put_wall(net_by_strike: Mapping[float, float], spot: float) -> float | None:
    below = {strike: net for strike, net in net_by_strike.items() if strike < spot}
    if not below:
        return None
    return min(below, key=lambda strike: below[strike])


def _side_strengths(
    net_by_strike: Mapping[float, float], spot: float, *, side: str
) -> dict[float, float]:
    """Síla profilu na straně zdi: call = NetGEX nad spotem, put = −NetGEX pod ním."""
    if side == "call":
        return {k: v for k, v in net_by_strike.items() if k > spot}
    # Put wall je argmin (nejzápornější NetGEX) — síla = převrácené znaménko
    return {k: -v for k, v in net_by_strike.items() if k < spot}


def _dominance(region: Mapping[float, float], wall: float | None) -> float | None:
    """Podíl síly zdi na součtu KLADNÉ síly strany (ADR-0010, #223).

    Koncentrovaný profil → ~1, plochý → ~1/N. Záporné hodnoty strany
    (opačné znaménko) zeď netvoří a do jmenovatele nepatří.
    """
    if wall is None:
        return None
    strength = region.get(wall, 0.0)
    if strength <= 0.0:
        return None
    total = sum(value for value in region.values() if value > 0.0)
    return strength / total


def _secondary_wall(
    net_by_strike: Mapping[float, float],
    spot: float,
    primary: float | None,
    side: str,
) -> float | None:
    """Druhé nejsilnější lokální maximum strany zdi (ADR-0008, #92).

    Kandidát musí být LOKÁLNÍ vrchol profilu (soused primární koncentrace není
    druhá zeď, jen její rameno) a mít aspoň SECONDARY_WALL_RATIO síly primární.
    """
    if primary is None:
        return None
    region = _side_strengths(net_by_strike, spot, side=side)
    strikes = sorted(region)
    values = [region[k] for k in strikes]
    primary_strength = region.get(primary, 0.0)
    if primary_strength <= 0.0:
        return None
    best: float | None = None
    best_value = 0.0
    for i, value in enumerate(values):
        if strikes[i] == primary or value <= 0.0:
            continue
        left = values[i - 1] if i > 0 else float("-inf")
        right = values[i + 1] if i < len(values) - 1 else float("-inf")
        # Lokální vrchol (plató drží první bod zleva): ostře nad levým sousedem,
        # aspoň roven pravému — rameno primární koncentrace neprojde
        if not (value > left and value >= right):
            continue
        if value > best_value:
            best_value = value
            best = strikes[i]
    if best is None or best_value < SECONDARY_WALL_RATIO * primary_strength:
        return None
    return best


@dataclass(frozen=True)
class LadderEntry:
    """Příčka GEX žebříku (#244): významný strike strany s podílem na její síle."""

    strike: float
    side: str  # "call" (nad spotem) / "put" (pod spotem)
    share: float


def compute_ladder(
    net_by_strike: Mapping[float, float],
    spot: float,
    *,
    top_n: int = 3,
    min_share: float = 0.1,
) -> list[LadderEntry]:
    """GEX žebřík (#244): top-N významných striků per strana dle |NetGEX|.

    Čtení „parametrů": zelené call úrovně nad cenou, červené put pod
    ní. Filtr podílu na kladné síle strany (metrika dominance, ADR-0010)
    vynechá šumové lokální extrémy — žebřík ukazuje JEN významné úrovně.
    Řazeno silou sestupně, per strana max top_n příček.
    """
    ladder: list[LadderEntry] = []
    for side in ("call", "put"):
        region = _side_strengths(net_by_strike, spot, side=side)
        total = sum(value for value in region.values() if value > 0.0)
        if total <= 0.0:
            continue
        ranked = sorted(
            ((strike, value / total) for strike, value in region.items() if value > 0.0),
            key=lambda item: item[1],
            reverse=True,
        )
        ladder.extend(
            LadderEntry(strike=strike, side=side, share=share)
            for strike, share in ranked[:top_n]
            if share >= min_share
        )
    return ladder


def _centroid(net_by_strike: Mapping[float, float]) -> float | None:
    total_abs = sum(abs(net) for net in net_by_strike.values())
    if total_abs == 0.0:
        return None
    return sum(strike * abs(net) for strike, net in net_by_strike.items()) / total_abs
