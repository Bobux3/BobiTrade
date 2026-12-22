# BobiTrade 2.1.1 (price checker do PoE2)

Najeżdżasz na przedmiot w grze, wciskasz **Ctrl+D** i nad grą pojawia się okienko z cenami z oficjalnego trade.

**Alt+D** w oknie nagród ekspedycji: obok każdej nagrody pojawia się cena (z poe.ninja, bez zapytań do trade), najdroższa na złoto. Jedno naciśnięcie to jedno zdjęcie ekranu odczytane wbudowanym OCR Windows; drugie Alt+D chowa ceny (same znikają po 25 s). Biblioteki OCR instaluje start.bat przy pierwszym uruchomieniu.

**Alt+D** pokazuje też ceny gemów z nagród (np. gemy Kalguuran 20 lvl): sprawdza je na trade po kolei, maks. 6 na jedno naciśnięcie.

**Alt+F** w oknie „Runeshape Combinations” ekspedycji ocenia runy: tęczowa ramka = obowiązkowe (Opulent, Power, Death), zielona = dobre (Bond, Oath, Time), czerwona = złe (Vision, Stone, Protective). Runy w złotej ramce (przechodzą dalej) mają grubszą ramkę. Każda oznaczona runa ma podpis z nazwą.

**Ctrl+G** na tablecie: szybka ocena modów bez zapytań do trade (VENDOR / SELL / GOOD / JACKPOT). Ten sam skrót na waystone liczy przydatne mody.

Skróty klawiszy zmienisz w ustawieniach: kliknij pole i naciśnij nowy skrót.

Napis **★ base** obok bazy mówi, jak często topowi gracze noszą rary na tej bazie (najedź myszką po szczegóły). Przydaje się przy białych i niebieskich bazach do craftu.

Przycisk **⌕** w okienku kopiuje tekst wyszukiwania z zaznaczonych modów (np. `"maximum life" "fire resistance"`). Wklej go Ctrl+V w pole wyszukiwania w stashu albo u handlarza, a gra podświetli podobne przedmioty.

W menu ikony przy zegarze widać, z kiedy są gwiazdki modów (i z ilu postaci) oraz kiedy odświeżono ceny. Historia wersji: `ZMIANY.md`.

## Uruchomienie
1. Zainstaluj Pythona z python.org (zaznacz „Add python.exe to PATH”).
2. Kliknij dwa razy `start.bat`. Za pierwszym razem zainstaluje biblioteki (1–2 min).
3. Gra w trybie **Windowed Fullscreen / Borderless**.
4. Okno konsoli ma zostać otwarte. Zamknięcie go wyłącza program.

## Co działa
- **Waluty, runy, esencje, fragmenty itd.**: cena od razu, z poe.ninja.
- **Unikaty**: od razu wyszukanie po nazwie na trade, 10 najtańszych ofert, min i mediana.
- **Rary i magiki**: lista modów z checkboxami i minimalną wartością (domyślnie 90% wartości z przedmiotu). Klikasz „Szukaj”.
- Waluta: **Auto** (poniżej 1 c w ex, poniżej 1 div w c, reszta w div) albo na sztywno Chaos / Exalted / Divine.
- „Szukaj modów od: 90% wartości”: obniża wartości modów w wyszukiwaniu (100–70%), żeby znaleźć więcej podobnych przedmiotów. Wartości można też wpisać ręcznie. Mody kluczowe (🔒) zostają z dokładną wartością: poziomy skilli („+# to Level of all … Skills”), dodatkowe strzały/pociski, Chain, maks. charge'e, Charm Slot, liczba totemów, „Grants Skill” oraz każda mała liczba całkowita do 5.
- Okienko można **przeciągać** myszką (za tytuł albo tło). Po przeciągnięciu przypina się w tym miejscu (📌). Kliknij 📌, żeby znów pokazywało się przy kursorze.
- **Tiery** przy modach (kopia zaawansowana): T1 = najlepszy, „T4/10” = 4. z 10 tierów na tej klasie (dane poe2db.tw). Zielony = górna 1/3, żółty = środek, pomarańczowy = dół.
- **Gwiazdki popytu** ★★★/★★/★: jak często topowe postacie (poe.ninja) mają ten mod na rarze w tym slocie. Bronie: ręcznie (za mała próbka). Dane: `data/mod_demand.json` (możesz edytować sekcję `overrides`).
- **Ocena 0–10** z gwiazdek × jakości tierów; na starcie zaznaczają się mody warte szukania (popyt × tier) i od razu leci wyszukiwanie.
- **DPS/obrona na górze**: pDPS (jak przy jakości 20%, tak liczy trade), eDPS, DPS, APS, crit; dla zbroi Armour/Evasion/ES/Spirit. Działają jako filtry; mody obrażeń wliczone w DPS są wtedy odznaczone.
- **Werdykt**: „✓ wystaw za ~X” (2. najtańsza oferta −5%) albo „✗ nie warto wystawiać” (poniżej `min_worth_listing_chaos`, domyślnie 1 c).
- **Przełącznik bazy** pod nazwą przedmiotu (kliknij): „⇄ Dowolne: Boots” (domyślnie, każda baza tego typu) albo „⇄ Baza: Silk Slippers” (tylko ta baza). Zapamiętywany.
- Duża karta „NAJTANIEJ NA RYNKU” z medianą 10 najtańszych ofert i liczbą ofert.
- „Otwórz trade” otwiera to samo wyszukiwanie w przeglądarce.
- Esc lub klik poza okienkiem chowa okienko.

## Ustawienia (`config.json`, tworzy się przy 1. uruchomieniu)
- `league`: „Conquerors of Wraeclast”
- `hotkey`: „ctrl+d”
- `min_value_percent`: 90
- `display_currency`: auto / chaos / exalted / divine
- `window_pos`: pozycja przypiętego okienka (null = przy kursorze)
- `status`: „online” albo „any”
- `manual_rates`: ręczne kursy (ile divine za 1 sztukę), gdyby poe.ninja nie działało
- `poesessid`: zwykle niepotrzebne. To klucz do Twojego konta, nikomu go nie podawaj.

## Zasady GGG
- Program nie klika ani nie gra za Ciebie. Jedno naciśnięcie Ctrl+D to jedno skopiowanie opisu przedmiotu (wbudowana funkcja gry) i jedno wyszukiwanie.
- Pilnuje limitów zapytań trade API: czyta nagłówki X-Rate-Limit i przy limicie pokazuje, ile czekać.

## Gdy coś nie działa
- **Skrót nie reaguje**: uruchom `start.bat` jako administrator (prawy klik). Gra mogła zostać uruchomiona z wyższymi uprawnieniami.
- **Błąd 403**: Cloudflare zablokował zapytanie. Daj znać, mamy plan B.
- **Nie odpalaj równocześnie Exiled Exchange 2**, bo ma ten sam skrót.

## Dalej
- Etap 2: AI wybiera wartościowe mody i proponuje cenę na podstawie znalezionych ofert.
- Etap 3: podświetlanie modów ważnych dla Blood Mage.

## Magiczne i zwykłe przedmioty, kolory okna
- Magik (niebieski) jest traktowany jak baza: szuka dowolnego przedmiotu tego typu (np. każde Boots) jako **magic**, tylko po jego modach. Implicit jest na liście nad modami, domyślnie odznaczony; Armour/ES też domyślnie odznaczone.
- Zwykły (biały/szary) przedmiot szuka dokładnie tej bazy jako normal.
- Kolor okna zależy od rzadkości: złoty = rare, niebieski = magic, szary = normal, pomarańczowy = unikat.

## Runy, sockety, item level
- **ᚱ Runy** (przełącznik pod nazwą): domyślnie „pomijam”, czyli mody z run nie są szukane, a DPS / Armour / Evasion / ES liczę bez tego, co dodają runy. Wtedy znajdzie też przedmioty z pustymi socketami.
- **Sockety:** wiersz z liczbą socketów. Bazowy max wg poe2db jest w `data/sockets.json` (body armour / 2H / łuki / kostury: 2, reszta: 1). Więcej socketów jest oznaczane ⚠ i od razu zaznaczane.
- **Item Level:** wiersz dla każdego przedmiotu (też unikatów), domyślnie zaznaczony tylko dla białych baz.

## Waluty i inne przedmioty z Currency Exchange
- Cena pochodzi z oficjalnego trade (Bulk Exchange): duża cena za 1 sztukę, pod nią liczba sztuk w tej cenie, a niżej 3 kolejne progi cenowe. Gdy trade nie odpowie, program bierze cenę z poe.ninja.

## Tablety: mody „jackpot”
- Najdroższe mody tabletów świecą na złoto ze znakiem ✦ (np. dodatkowe rerolle Favourów w Ritual, szansa na Omeny, dodatkowe losowe mody mapy, dodatkowy Verisium Remnant w Expedition). U góry pojawia się wtedy napis „JACKPOT”.
- Mody ★★ (np. tańsze rerolle, rarity, więcej rarów) są zaznaczane, a bazowe (ilość Waystone'ów, Effectiveness) są wyszarzone.
- Lista jest w `data/jackpots.json`: źródła poe2db.tw i poradniki 1.0. Możesz ją edytować.

## Ikonka w zasobniku i ustawienia
- `start.bat` po starcie znika: program siedzi jako złota ikonka **₵** obok zegara (czasem pod strzałką ^).
- Kliknięcie ikonki (albo prawy klik i „Ustawienia…”) otwiera **panel ustawień**: liga, skrót, waluta, oferty online/wszystkie, domyślny % modów, próg „warto wystawiać”, domyślne bazy i runy, tytuł okna gry, reset pozycji okienka. Zmiany działają od razu, także zmiana skrótu.
- Menu ikonki ma też „Otwórz folder”, „Pokaż log (błędy)” i „Wyłącz”.
- Gdy coś nie działa, odpal `start-debug.bat`: wtedy widać czarne okno z komunikatami. Błędy z normalnego trybu trafiają do `price-checker.log`.
- Druga kopia programu się nie uruchomi (zabezpieczenie przed podwójnym Ctrl+D).
