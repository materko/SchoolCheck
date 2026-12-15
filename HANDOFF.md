# Odovzdanie session do Claude Code

Session prebehla 2026-12-14 v aplikácii Claude Desktop (agent mode). Tento súbor zhŕňa, čo vzniklo a prečo.

## 1. Priebeh session

1. Používateľ chcel násobilku a delenie do 5. Claude dal tabuľky · 1 až · 5 a : 1 až : 5 (činitele 1–10, výsledky do 50).
2. Používateľ chcel 20 príkladov. Claude dal 10 príkladov na násobenie a 10 na delenie, aj s výsledkami. Tieto príklady sú v `examples/nasobilka-delenie-do-5.txt`.
3. Používateľ chcel aplikáciu do tabletu. Claude text vygeneruje a pošle do aplikácie. Dieťa vypočíta príklady alebo doplní vybrané slová. Claude potom prečíta, čo dieťa napísalo.
4. Používateľ chcel celú session pripravenú na prenos do Claude Code. Výsledok je tento priečinok.

## 2. Požiadavky používateľa

- Tablet: Android.
- Nasadenie: webová aplikácia v Dockeri.
- Prenos: aplikácia má MCP server. Claude cez MCP vloží test a vytiahne odpovede.
- Odpovede: dieťa píše prstom. Klávesnica je voliteľná.
- Kontrola: rodičovi stačí vidieť písmo prstom ako obrázok.
- Doplňovačka i/y: tlačidlá aj klávesnica aj písanie prstom.

## 3. Rozhodnutia

| Rozhodnutie | Dôvod |
|---|---|
| Python + `mcp` SDK v1 (FastMCP), jeden proces | MCP, REST a statické súbory bežia na jednom porte 8080. `custom_route` pridá REST bez FastAPI. |
| `mcp>=1.20,<2` | Verzia 2.3.0 premenovala FastMCP na MCPServer. API v1 je overené testom. |
| SQLite v Docker volume `ulohy-data` | Žiadna ďalšia služba. Pomenovaný volume má správne práva pre používateľa `app` (uid 1000). |
| Streamable HTTP, `stateless_http=True`, `json_response=True` | Jednoduché pripojenie z Claude Code (`type: http`) aj cez `mcp-remote`. |
| `APP_TOKEN` chráni `/mcp` a pohľad rodiča | Hlavička `Authorization: Bearer` alebo `?token=`. Aplikácia pre dieťa token nepotrebuje. |
| Textový formát so značkami `[..]`, `{..}`, `[[..]]` | Claude ho napíše bez chyby. Rodič ho prečíta. Kľúč je v texte, tablet ho nedostane. |
| Písmo prstom = ťahy v `localStorage`, PNG pri odovzdaní | Funguje „Späť“, rozpracovaný test prežije zatvorenie Chrome. Malé políčka sa orežú na kreslenú oblasť. |
| Odpoveď prstom má stav `manual` | Server nerobí rozpoznávanie písma. Claude obrázok vidí cez `get_results` a zhodnotí ho. |
| Jedno odovzdanie na test | `reopen_test` zmaže odpovede, ak má dieťa test opakovať. |

## 4. Stav

- Hotové a otestované: MCP nástroje, REST, hodnotenie, obrázky v `get_results`, token (401 bez tokenu).
- UI je otestované v headless Chromium (1280×800, dotyk): zoznam, kreslenie, klávesnica, tlačidlá i/y, veľká plocha, odovzdanie, výsledok. V konzole nie sú chyby.
- Docker image nie je zostavený. Sandbox session nemal Docker. Prvý `docker compose up --build` je teda prvý test Dockerfile.
- Na skutočnom Android tablete aplikácia ešte nebežala.

## 5. Súbory, ktoré musí vytvoriť používateľ

Politika session zakázala zápis do `.env*` a `.mcp.json`. Obsah týchto súborov je v `README.md`:

- `.env` s riadkom `APP_TOKEN=<token>`.
- `.mcp.json` pre Claude Code. Číta `SKOLSKE_ULOHY_URL` a `SKOLSKE_ULOHY_TOKEN` z prostredia.

## 6. Prvé kroky v Claude Code

1. Vytvor `.env` a `.mcp.json` podľa `README.md`.
2. Spusti `docker compose up -d --build` a over `http://localhost:8080`.
3. Nastav `SKOLSKE_ULOHY_URL` a `SKOLSKE_ULOHY_TOKEN` a spusti `claude` v tomto priečinku.
4. Over pripojenie príkazom `/mcp`. Server `skolske-ulohy` má ukázať 6 nástrojov.
5. Požiadaj Claude: „Pošli do tabletu test z examples/nasobilka-delenie-do-5.txt.“
6. Po vypracovaní požiadaj: „Skontroluj výsledky posledného testu.“

## 7. Možné ďalšie kroky

- Rodič potvrdí alebo opraví odpoveď `manual` (nový nástroj `grade_answer`) a dieťa uvidí výsledok.
- Viac detí (profily).
- Časovač testu a štatistika chýb (napríklad ktoré násobky robia problém).
- Service worker pre offline režim.
- Prechod na `mcp` v2 (`MCPServer`).

## 8. Verzia 2 (2026-12-14, Claude Code)

| Rozhodnutie | Dôvod |
|---|---|
| Viac žiakov; tablet sa spáruje 6-miestnym kódom (15 min, jednorazový) a dostane vlastný token | Tablet bez hesla; admin tablet odpojí; DB drží iba hash tokenu |
| Admin cez Authelia: Traefik router `schoolcheck-admin` pre `/admin` a `/api/admin`, aplikácia verí `Remote-User` | Prihlásenie rieši existujúce SSO; kontajner nepublikuje port |
| `MCP_TOKEN` (Bearer) pre `/mcp`, `APP_TOKEN` zrušený | Claude Code sa pripojí cez `type: http` bez Authelia |
| Stav úlohy `assigned → submitted → returned/approved`, každé odovzdanie je pokus | Kontrola cez AI (`review_test`) aj admin; žiak opraví vrátenú úlohu |
| Kľúč ide do tabletu až pri `approved` | Žiak pri prepracovaní neodpíše kľúč |
| Obrázky: `![popis](meno)`, kreslenie na obrázok `[[popis \| meno]]`, veľká plocha aj s klávesnicou | Generický obsah; server obrázky uloží pri vytvorení (URL iba na verejné IP) |
| Ťahy prsta sa ukladajú s pokusom | Vrátená úloha sa v tablete predvyplní aj s kresbou |

Stav: smoke test a UI test (tablet 768×1024, admin 1280×900) v headless Chromium prešli. Docker image nie je zostavený a na skutočnom tablete aplikácia ešte nebežala.

## 9. Živé obnovenie a notifikácie (2026-12-15)

| Rozhodnutie | Dôvod |
|---|---|
| `store.listeners` dostanú každú zmenu úlohy (created, submitted, reviewed, deleted) | Jedno miesto pre MCP aj admin |
| Tablet číta `/api/device/events` (SSE) cez `fetch`, nie `EventSource` | `EventSource` nevie poslať hlavičku `Authorization`; token nejde do URL |
| Ping každých 25 s, tablet sa pripojí znova po 70 s ticha a pri zobudení | Spojenie spiaceho tabletu môže odumrieť bez chyby |
| Pri vypĺňaní úlohy sa obrazovka neprekreslí | Dieťaťu nič nezmizne pod rukou |
| Zoznam sa navyše obnoví časovačom (120 s so spojením, 20 s bez neho) | Poistka, keď spojenie nefunguje |
| Notifikácia o odovzdaní: POST na `NOTIFY_URL` (ntfy) v samostatnom vlákne | Odovzdanie v tablete nečaká na notifikáciu |
| Adresa notifikácie sa nastavuje v admine (Nastavenia), tabuľka `settings`; `NOTIFY_URL` je iba predvolená hodnota | Bez úpravy `.env` a reštartu kontajnera; tému si rodič skopíruje do mobilu |
| Oprava: `showList()` pridával nový `setInterval` pri každom volaní | Časovačov pribúdalo dvojnásobne, neskoro načítaný zoznam prekreslil otvorenú úlohu |

MCP klient (Claude Code) nedostane správu sám od seba. O odovzdaní sa dozvie rodič z notifikácie a potom požiada Claude o kontrolu.
