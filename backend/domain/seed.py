from domain.bend_fixtures import mixed

# 演示用停折线（重建峰力跌破该力值即达寿终折数）
DEFAULT_STOP_LINES = {"washi": 6.0, "mulberry": 7.0}

# 每个纸铰多循环退化试条：随循环增加压低整体力水平，用于峰力退化外推。
DEGRADATION_CYCLES = (4, 12, 16)


def _degraded(low, high, cycle):
    decay = 1.0 - 0.012 * (cycle - 1)
    return mixed(low * decay, high * decay)


def seed(conn):
    for material, multiplier in (("washi", 1), ("mulberry", 1.25)):
        for i in range(14):
            profile = mixed(multiplier * (0.4 + (i % 6) * 0.4), multiplier * (0.3 + (i % 4) * 0.65))
            conn.execute("INSERT INTO reference_bend_profiles VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                         (f"{material.upper()}-ARC-{i:02}", material, profile))
        conn.execute(
            """INSERT INTO fold_stop_lines(construction,stop_force) VALUES (%s,%s)
               ON CONFLICT (construction) DO NOTHING""",
            (material, DEFAULT_STOP_LINES[material]),
        )
    edition = conn.execute(
        """INSERT INTO screen_editions(accession,edition,workshop,construction)
           VALUES ('SCREEN-K17',1,'青槐装裱室','washi')
           ON CONFLICT DO NOTHING RETURNING id"""
    ).fetchone()
    if edition is None:
        edition = conn.execute("SELECT id FROM screen_editions WHERE accession='SCREEN-K17' AND edition=1").fetchone()
    for side, profile in (("left", mixed(1.2, 1.1)), ("right", mixed(1.15, 1.2))):
        conn.execute(
            """INSERT INTO bend_coupons(code,edition_id,side,cycle,resistance)
               VALUES (%s,%s,%s,8,%s) ON CONFLICT DO NOTHING""",
            (f"K17-{side.upper()}-08", edition["id"], side, profile),
        )
    for side, low, high in (("left", 1.2, 1.1), ("right", 1.15, 1.2)):
        for cycle in DEGRADATION_CYCLES:
            conn.execute(
                """INSERT INTO bend_coupons(code,edition_id,side,cycle,resistance)
                   VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (f"K17-{side.upper()}-{cycle:02}", edition["id"], side, cycle,
                 _degraded(low, high, cycle)),
            )
