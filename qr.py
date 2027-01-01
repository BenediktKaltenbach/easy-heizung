"""Kleiner QR-Code-Erzeuger für kurze Texte (bis 106 Zeichen), Fehlerkorrektur M."""

# Version: (Datenbytes gesamt, Korrekturbytes je Block, Blöcke). Version 5 fehlt, der Testleser las sie nicht.
GROESSEN = {1: (16, 10, 1), 2: (28, 16, 1), 3: (44, 26, 1), 4: (64, 18, 2), 6: (108, 16, 4)}
MASKEN = (
    lambda x, y: (x + y) % 2, lambda x, y: y % 2, lambda x, y: x % 3, lambda x, y: (x + y) % 3,
    lambda x, y: (x // 3 + y // 2) % 2, lambda x, y: x * y % 2 + x * y % 3,
    lambda x, y: (x * y % 2 + x * y % 3) % 2, lambda x, y: ((x + y) % 2 + x * y % 3) % 2,
)


def _mal(a, b):
    """Multiplikation im Zahlenraum der QR-Fehlerkorrektur."""
    r = 0
    for i in range(7, -1, -1):
        r = (r << 1) ^ (r >> 7) * 0x11D
        r ^= (b >> i & 1) * a
    return r


def _korrektur(daten, anzahl):
    teiler, wurzel = [0] * (anzahl - 1) + [1], 1
    for _ in range(anzahl):
        for i in range(anzahl):
            teiler[i] = _mal(teiler[i], wurzel) ^ (teiler[i + 1] if i + 1 < anzahl else 0)
        wurzel = _mal(wurzel, 2)
    rest = [0] * anzahl
    for b in daten:
        faktor = b ^ rest.pop(0)
        rest.append(0)
        rest = [r ^ _mal(t, faktor) for r, t in zip(rest, teiler)]
    return rest


def _codewoerter(roh, version):
    gesamt, korrektur, bloecke = GROESSEN[version]
    bits = f"0100{len(roh):08b}" + "".join(f"{b:08b}" for b in roh) + "0000"
    daten = [int(bits[i:i + 8].ljust(8, "0"), 2) for i in range(0, len(bits), 8)]
    daten += [(0xEC, 0x11)[i % 2] for i in range(gesamt - len(daten))]
    laenge = gesamt // bloecke
    teile = [daten[i * laenge:(i + 1) * laenge] for i in range(bloecke)]
    return [b for spalte in zip(*teile) for b in spalte] + [
        b for spalte in zip(*(_korrektur(t, korrektur) for t in teile)) for b in spalte]


def _strafe(m):
    n, summe = len(m), 0
    for zeilen in (m, list(zip(*m))):
        for z in zeilen:
            s = "".join("#" if v else "." for v in z)
            for lauf in s.replace("#.", "# .").replace(".#", ". #").split():
                summe += len(lauf) - 2 if len(lauf) >= 5 else 0
            summe += 40 * sum(s.startswith(("#.###.#....", "....#.###.#"), i) for i in range(n - 10))
    summe += 3 * sum(m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1] for y in range(n - 1) for x in range(n - 1))
    return summe + 10 * int(abs(sum(map(sum, m)) * 20 / n / n - 10))


def matrix(text):
    """Liste von Zeilen, 1 = schwarz."""
    roh = text.encode()
    version = next((v for v, g in GROESSEN.items() if len(roh) + 2 <= g[0]), None)
    if not version:
        raise ValueError("Text zu lang für den QR-Code")
    n = 17 + 4 * version
    m = [[None] * n for _ in range(n)]
    for mx, my in ((3, 3), (n - 4, 3), (3, n - 4)):  # große Ecken
        for y in range(max(0, my - 4), min(n, my + 5)):
            for x in range(max(0, mx - 4), min(n, mx + 5)):
                m[y][x] = int(max(abs(x - mx), abs(y - my)) not in (2, 4))
    if version > 1:  # kleines Quadrat
        for y in range(n - 9, n - 4):
            for x in range(n - 9, n - 4):
                m[y][x] = int(max(abs(x - n + 7), abs(y - n + 7)) != 1)
    for i in range(8, n - 8):
        m[6][i] = m[i][6] = 1 - i % 2
    # Plätze für die Formatangabe: Bit i steht an zwei Stellen (x, y)
    erste = [(8, i) for i in range(6)] + [(8, 7), (8, 8), (7, 8)] + [(14 - i, 8) for i in range(9, 15)]
    zweite = [(n - 1 - i, 8) for i in range(8)] + [(8, n - 15 + i) for i in range(8, 15)]
    for x, y in erste + zweite:
        m[y][x] = 0
    m[n - 8][8] = 1
    frei = [(x, y) for i, rechts in enumerate([s for s in range(n - 1, 0, -2) if s > 6] + [5, 3, 1])
            for y in (range(n) if i % 2 else range(n - 1, -1, -1)) for x in (rechts, rechts - 1) if m[y][x] is None]
    bits = "".join(f"{b:08b}" for b in _codewoerter(roh, version)).ljust(len(frei), "0")
    ergebnisse = []
    for nr, maske in enumerate(MASKEN):
        k = [z[:] for z in m]
        for (x, y), bit in zip(frei, bits):
            k[y][x] = int(bit) ^ (maske(x, y) == 0)
        rest = nr
        for _ in range(10):
            rest = rest << 1 ^ (rest >> 9) * 0x537
        angabe = (nr << 10 | rest) ^ 0x5412
        for plaetze in (erste, zweite):
            for i, (x, y) in enumerate(plaetze):
                k[y][x] = angabe >> i & 1
        ergebnisse.append((_strafe(k), nr, k))
    return min(ergebnisse)[2]


def svg(text):
    m = matrix(text)
    n = len(m) + 8
    punkte = "".join(f"M{x + 4} {y + 4}h1v1h-1z" for y, z in enumerate(m) for x, v in enumerate(z) if v)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n} {n}" shape-rendering="crispEdges">'
            f'<path fill="#fff" d="M0 0h{n}v{n}H0z"/><path d="{punkte}"/></svg>')
