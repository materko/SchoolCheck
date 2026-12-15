# SchoolCheck

Webová aplikácia pre tablet. AI (Claude) cez MCP pošle žiakovi úlohu. Žiak úlohu vypracuje prstom, tlačidlami alebo na klávesnici a stlačí „Hotovo“. AI cez MCP načíta odpovede aj obrázky písma a úlohu skontroluje. Admin môže úlohu skontrolovať aj v admin rozhraní. Úlohu potom schváli alebo vráti žiakovi na prepracovanie.

## Ako to funguje

| Časť | Adresa | Prístup |
|---|---|---|
| Tablet žiaka | `/` | bez hesla; tablet raz spáruješ 6-miestnym kódom a potom posiela vlastný token |
| Admin | `/admin`, `/api/admin/...` | cez Authelia (reverse proxy nastaví hlavičku `Remote-User`) |
| MCP pre AI | `/mcp` | hlavička `Authorization: Bearer <MCP_TOKEN>` |

Stav úlohy:

1. `assigned`: úloha čaká na žiaka.
2. `submitted`: žiak stlačil „Hotovo“ a úloha čaká na kontrolu.
3. `returned`: kontrola vrátila úlohu. Žiak vidí správu, červené políčka a rady a opraví ich.
4. `approved`: kontrola úlohu schválila.

Každé odovzdanie je nový pokus. História pokusov a kontrol ostane uložená.

## Nasadenie (Docker + Traefik + Authelia)

1. Naklonuj repozitár na server s Dockerom a Traefikom.
2. Vytvor vedľa `docker-compose.yml` súbor `.env`:

   ```
   MCP_TOKEN=<výstup príkazu: openssl rand -hex 32>
   SCHOOLCHECK_HOST=schoolcheck.example.com
   TRAEFIK_NETWORK=proxy
   TRAEFIK_ENTRYPOINT=websecure
   TRAEFIK_CERTRESOLVER=letsencrypt
   AUTHELIA_MIDDLEWARE=authelia@docker
   # voliteľné:
   # ADMIN_USERS=meno1,meno2      (prázdne = každý, koho Authelia pustí)
   # DATA_PATH=/cesta/na/data     (predvolene Docker volume schoolcheck-data; adresár musí patriť uid 1000)
   # NOTIFY_URL=https://ntfy.sh/<tajný-názov>   (predvolená adresa notifikácií; v admine → Nastavenia ju prepíšeš)
   # NOTIFY_TOKEN=<token>          (iba pre vlastný ntfy server s prístupom cez token)
   ```

3. Spusti `docker compose up -d --build`.
4. Pridaj do Authelia pravidlo pre admin cesty:

   ```yaml
   access_control:
     rules:
       - domain: 'schoolcheck.example.com'
         resources: ['^/admin([/?].*)?$', '^/api/admin([/?].*)?$']
         subject: 'group:admins'
         policy: 'two_factor'
   ```

   Traefik posiela do Authelia iba router `schoolcheck-admin`. Tablet a `/mcp` idú mimo Authelia.

5. Otvor `https://<SCHOOLCHECK_HOST>/admin` a vytvor žiaka.

Bezpečnosť:

- Kontajner nepublikuje port. Na aplikáciu sa dostane iba Traefik. Hlavičke `Remote-User` aplikácia verí, preto port nesmie byť dostupný inak.
- Server nenaštartuje bez `MCP_TOKEN`.
- Databáza drží iba SHA-256 hash tokenu tabletu. Tablet odpojíš v admine.
- Tablet nikdy nedostane kľúč pred schválením úlohy.

## Tablet

1. V admine pri žiakovi stlač „Spárovať tablet“. Uvidíš 6-miestny kód (platí 15 minút) a odkaz.
2. Na tablete v Chrome otvor `https://<SCHOOLCHECK_HOST>` a zadaj kód. Môžeš otvoriť aj odkaz `…/#pair=<kód>`.
3. V menu Chrome vyber „Pridať na plochu“.

Rozpracovaná úloha ostane uložená v tablete. Žiak ju môže dokončiť neskôr.

Zoznam úloh sa obnoví sám, keď príde nová úloha alebo kontrola. Server posiela zmeny do tabletu cez `/api/device/events` (Server-Sent Events). Keď spojenie vypadne, tablet sa pripojí znova a zoznam načíta. Pri zobudení tabletu sa zoznam tiež obnoví.

## Notifikácia o odovzdaní

Keď žiak odovzdá úlohu, server pošle krátku správu na adresu ntfy: meno žiaka, názov úlohy a počty správnych, nesprávnych a ručne kontrolovaných políčok. Ťuknutím na správu sa otvorí úloha v admine.

1. V admine otvor **Nastavenia**, klikni na **Nová tajná téma** a **Uložiť**.
2. Do mobilu nainštaluj aplikáciu ntfy a prihlás sa na odber témy. Tému aj adresu skopíruješ tlačidlom v Nastaveniach.
3. Klikni na **Poslať skúšobnú správu**.

Adresa z admina sa ukladá do databázy a má prednosť pred `NOTIFY_URL` v `.env`. `NOTIFY_URL` platí, kým adresu v admine neuložíš.

Kto pozná názov témy, číta správy. Pre vlastný ntfy server s prístupom cez token nastav aj `NOTIFY_TOKEN`. Server posiela text metódou POST a parametre `title`, `tags` a `click` v URL, takže funguje aj s iným webhookom.

## Pripojenie ku Claude Code

Repozitár obsahuje súbor `.mcp.json`. Claude Code ho načíta, keď spustíš `claude` v priečinku repozitára:

```json
{
  "mcpServers": {
    "schoolcheck": {
      "type": "http",
      "url": "${SCHOOLCHECK_URL:-https://schoolcheck.alagezia.eu}/mcp",
      "headers": { "Authorization": "Bearer ${SCHOOLCHECK_MCP_TOKEN}" }
    }
  }
}
```

Pred spustením `claude` nastav premennú prostredia `SCHOOLCHECK_MCP_TOKEN` (hodnota `MCP_TOKEN` zo servera). `SCHOOLCHECK_URL` nastav iba pre iný server. Token nedávaj do súboru v repozitári. Príkaz `/mcp` v Claude Code má ukázať server `schoolcheck` s 8 nástrojmi.

Príklad: „Pošli žiakovi Adam úlohu z examples/nasobilka-delenie-do-5.txt.“ Potom: „Skontroluj odovzdané úlohy.“

## MCP nástroje

| Nástroj | Čo robí |
|---|---|
| `list_students()` | Vypíše žiakov, tablety a počty úloh. |
| `create_test(student, title, content, images=None, show_results=True)` | Vytvorí úlohu pre žiaka. `images` = `{meno: SVG / data URL / base64 / https URL}`. |
| `upload_image(source)` | Uloží obrázok a vráti `img:<id>`. |
| `list_tests(student="", status="")` | Vypíše úlohy, stav a výsledok. `status=submitted` = čaká na kontrolu. |
| `get_test(test_id)` | Vráti text úlohy. |
| `get_results(test_id, include_images=True)` | Vráti posledný pokus: odpovede, kľúč, stav a obrázky písma. |
| `review_test(test_id, decision, feedback="", marks=None, notes=None)` | `approved` = schváli, `returned` = vráti na prepracovanie. `marks` = `{p3: correct/wrong}`, `notes` = `{p3: rada}`. |
| `delete_test(test_id)` | Zmaže úlohu aj pokusy. |

## Formát textu úlohy

```
# Nadpis                             -> nadpis
Obyčajný text                        -> text
3 · 4 = [12]                         -> políčko, správna odpoveď 12 (prst alebo klávesnica)
[12|dvanásť]                         -> viac správnych odpovedí
[?]                                  -> políčko bez kľúča (kontroluje AI alebo admin)
b{i|*y}t                             -> tlačidlá i / y, hviezdička označuje správnu voľbu
[[Napíš vetu.]]                      -> veľká plocha: prst alebo klávesnica
[[Zakrúžkuj trojuholníky. | obr1]]   -> kreslenie prstom na obrázok obr1
![Tri jablká](obr1)                  -> obrázok
![Tri jablká](obr1 =120)             -> obrázok s výškou 120 px
prázdny riadok                       -> medzera
```

Obrázok je meno z parametra `images`, `img:<id>` alebo https URL. Server obrázok stiahne a uloží pri vytvorení úlohy. Odpoveď z veľkej plochy a odpoveď písanú prstom server neopraví sám. Taká odpoveď má stav „na kontrolu“ (`manual`).

Príklady úloh sú v priečinku `examples/`.

## Vývoj bez Dockera

```bash
pip install -r requirements.txt
cd app && DATA_DIR=./data MCP_TOKEN=test PORT=8080 DEV_ADMIN_USER=dev python server.py
SCHOOLCHECK_URL=http://127.0.0.1:8080 SCHOOLCHECK_MCP_TOKEN=test python tests/smoke_test.py   # v druhom termináli, bez DEV_ADMIN_USER
```

`DEV_ADMIN_USER` otvorí `/admin` bez Authelia. Nastav ho iba pri vývoji, nikdy na serveri. Smoke test potrebuje prázdnu databázu a server bez `DEV_ADMIN_USER`.
