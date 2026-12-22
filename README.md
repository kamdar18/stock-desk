# StockDesk — NSE swing screener + options + paper trading

Website 4 tab ma:

| Tab | Shu batave |
|---|---|
| **Equity swing** | Nifty 200: 50 & 200 DMA upar, 20 EMA sudhi pullback, aaje bullish candle · sector Nifty karta majboot · 2 week ma kharab news nahi, 15 din ma results/event nahi · company (4 quarter profit, devu, promoter, pledge) · ₹1,000 risk, max ₹25,000/stock, 3-4 position, target 2× risk, qty = floor(1000 / (entry − SL)) |
| **Stock list** | Nifty 500 ek najar ma, group pramane (All, Nifty 100, Nifty 100 bahar, ane darek sector jem ke Metals & Mining). % badlav **gai kaal na close** thi ke **aaj na open** thi (button). Be column: **Advances** (lila, count sathe) ane **Declines** (lal), "Top 5 only" no option. Breadth bar (group na ketla % stock upar), sector ranking (kaya sector ma sauthi vadhu kharidi; sector dabavo to e khule), **Fastest up / down (15 min)**: chhella 15 minute ma sauthi vadhu chadhyo / padyo stock. **Streak**: 🚀x5 = 5 candle satat lila (close open thi upar), 🔴x5 = satat lal; 1D daily candle par (bajar chalu hoy tyare aaj no candle pan ganay) ane 15m 15-minute candle par. **Trend**: 5m, 15m, 1H, 4H, 1D, 1W ma ketla up che, jem ke 4/6 (up = close 20 EMA upar; Dhan 3m candle nathi aapto); stock dabavo to darek timeframe dekhay. **F&O**: je stock na NSE par stock option che ena nam pachhi `F&O 750` nishan (750 = lot size), Dhan ni scrip list (`dhan_scrip_master.csv`, scan roj navi lave) mathi; nishan nathi = option nathi. **Table** view: symbol, F&O lot, close, % badlav, volume, RVOL (aaj nu volume, chhella 20 divas na same samay sathe), streak, trend; column dabavo to sort. Live bhav bajar vakhte dar minute save thay (`stock_list.py snap`, run_live.sh), 15m streak / trend / volume dar 15 minute (`stock_list.py frames`, run_frames.sh, 5-minute candle `tf_cache/` ma), daily streak 3:45 PM na scan pachhi (`stock_list.py streaks`). Bajar bandh hoy (shani-ravi, raja, 9:15 pela) ane live bhav na hoy tyare chhella divas na close thi list dekhay ("Last close" lakhelu aave). Aa list stock shodhva mate che, buy niyam nathi |
| **Equity options** | Upar na BUY stock mate: F&O che ke nahi, lot size, ~15 din cover kare evi expiry na ATM / ITM call premium, 1 lot no kharcho = max nuksan, break-even, ₹1,000 niyam karta ketla gana |
| **Paper trading** | Be alag ledger: **Equity** ane **Options**, darek nu potanu P&L. Live bhav, bhav vanchyo e samay, SL/target sudhi nu antar |
| **Options paper niyam** | Ek same fakt **1 option trade** khulli (sauthi upar na rank valo setup, 1 lot ATM call). Stock SL ke target par jaay, 15 din thay, ke expiry no aagal no divas aave tyare option pan bandh. Vadhare khulla hoy to baaki na `CANCELLED` (P&L ₹0). Badalvu hoy to env ma `SWING_MAX_OPTIONS` |
| **Option trade niyam** | Option trade ochha pan saara: fakt rank 1 no pick je badha check pass kare (pledge hath thi tapaasvanu) ane Nifty 50 DMA upar hoy tyare. Strike evo jeno stock target sudhi andaaje ₹3,000 nafo bane ane premium SL sudhi nu risk sauthi ochhu (₹1,000 niyam ma bese to e). Darek option ne premium **SL** (entry thi 33% niche) ane **target** (₹2,000-₹3,000 nafo vala premium), card par dekhay. **+₹3,000** e bandh (`TARGET`), premium SL e bandh (`SL`), nafo +₹2,000 thai ne pacho ₹2,000 aave to bandh (`TRAIL`). Stock na SL / target pan chalu. Bajar vakhte **dar minute** check. Badalvu hoy to env ma `SWING_OPT_SL_PCT`, `SWING_TRAIL_START`, `SWING_OPT_TARGET` |
| **Live alert** | Bajar chalu hoy (9:15-3:30, Som-Shukra) tyare dar minute: paper stock SL ke target aave to paper trade e bhave bandh, eno option pan bandh. Watch list no stock trigger upar jaay, ke scan navo paper trade khole, to alert. Badha alert Paper trading tab ma dekhay che (Telegram jaruri nathi) |
| **Backtest** | Equity swing na niyam chhella ~2 varas ma kevi chalya hot: trades, win rate, avg nafo/nuksan, max drawdown, kul P&L (₹1 lakh, ₹1,000 risk). News, results, company check ane options no itihas nathi etle e test nathi thata. Athvadiye ek vaar 3:45 PM na scan pachhi chale |
| **Chart** | Backtest na trade chart par: **15-min backtest** (15-minute candle, `intraday_cache/`) ke **Daily backtest** (daily candle) ke **Range breakout** (15-minute candle; range high pan line tarike) ke **Breakout v2** (trailing SL nu chhellu level "Last SL" line tarike). Stock pasand karo: entry no arrow (lilo = nafo, lal = nuksan), exit na circle (T1, T2, T3, SL, BE, EOD, TIME, SECTOR). Trade dabavo to e divas par zoom ane entry, SL, T1-T3 ni line. "Unseen" = chhella 6 mahina na trade jena par niyam judge thaya. Backtest ek vaar fari chalavo (`run_intradaytest.sh`, `run_sectortest.sh`) to badha trade save thay. Chart library unpkg.com thi aave che. Fakt jova mate |
| **Pick score** | Darek BUY pick ne 0-100 score: trend (50 DMA upar ane chadhto), Nifty ane sector karta 1 ane 3 mahina ni takat, pullback ma volume ochhu ane chadhta divase vadhu, upar na resistance sudhi jagya (entry thi 2× risk karta ochhi jagya hoy to pick skip), SL ATR (volatility) ne anusar, 4 quarter profit, ane bajar (Nifty 50 DMA upar, ketla stock 50 DMA upar). Fakt score **60 ke vadhu** vala ane divas na **vadhu ma vadhu 2** navo paper trade. Koi pick laayak na hoy to aaje koi trade nahi. Badalvu hoy to env ma `SWING_MIN_SCORE`, `SWING_MAX_NEW` |
| **Weekly self-check** | Dar shanivare 9 AM: 6-7 niyam na variant (score cut, Nifty filter, holding days, target, resistance jagya) juna data par chakase, ane chhella 6 mahina (je data par tune nathi karyu) par kevi chalya e Backtest tab ma hamna na niyam ni baaju ma batave. Saru lage to **Use** dabavo; tame na dabavo tya sudhi kai badlatu nathi. "Back to default rules" thi pacha mul niyam |
| **Safety stop** | Paper khato (equity + options) eni top value thi **₹10,000** niche jaay to nava paper trade bandh. Paper trading tab ma dekhay; **Resume** dabavo to pacha chalu. Badalvu hoy to env ma `SWING_DD_LIMIT` |
| **Why not this stock?** | Equity swing tab ma koi pan Nifty 200 stock lakho (dakhla tarike BHARTIARTL): chhella scan ma kayo niyam ene bahar rakhyo e aankda sathe dekhay (pullback, breakout, sector, Nifty karta 1 ane 3 mahina, pick score, resistance). Aaje breakout thayela stock ni list pan |
| **Breakout setup** | Biju setup: 50 ane 200 DMA upar, aaje no close chhella 20 divas na sauthi uncha close upar, 1.5× volume, majboot close, 20 EMA thi 8% karta vadhu door nahi. Backtest ma pullback ni baaju ma, ane shanivar na self-check ma "Breakout setup" ane "Pullback or breakout setup" tarike chakase. Tame **Use** na dabavo tya sudhi paper trade fakt pullback setup thi j |
| **Backtest: trade kem bandh thaya** | Stop loss, target ane samay (15 divas) pramane ketla trade, win rate, sarerash ane kul P&L, ane saral bhasha ma su kharab che |
| **Option expiry switch** | Paper trading tab par button: **Use next month expiry** dabavo to option trade aavta mahina ni expiry le (ochha ma ochha 30 divas door, jem ke 11 Dec e 26 Jan). Bandh hoy tyare juno niyam: aa mahina ni expiry jo 15 divas bachya hoy. Aavta scan thi lagu, khulla trade potani expiry rakhe |
| **Expiry ni tulna** | Darek option paper trade sathe e j strike biji expiry par pan chalave (button bandh hoy to aavta mahina ni, chalu hoy to aa mahina ni), e j niyam (premium SL, ₹3,000 target, ₹2,000 lock, stock na SL/target, expiry) sathe. Paper trading tab ma "This month vs next month expiry": baney no P&L ane kai expiry ketli vaar saari. Aa fakt tulna che, paper P&L ma ganatu nathi |
| **Expiry button nu record** | Button dabavta pehla "pakku?" puche. Kyare chalu/bandh thayu e samay button pase dekhay. Setting `paper_settings.json` ma che, install/update ene adtu nathi. Tulna vibhag hamesha dekhay; trade na hoy to "No comparison yet" |
| **Weekly report** | Dar shanivare 9 AM: Equity ane Options no athvadiya no hisaab, Paper trading tab ma |
| **Stop-loss test** | Backtest tab: e j entry par 6 SL ni sarkhamni (10 divas low = haal no SL, 5 divas low, 1/1.5/2 ATR, 50 DMA niche close). Rules now ane "best pick, 1 open" banne par. Juna data par pasand, chhella 6 mahina par chakasni. Shanivare 9 AM aapoaap, ke "Run stop-loss test now" button. Live scan ane paper trading no SL badlato nathi |
| **G2 reversal** | Juno G2 scan ane eno paper khato (badlav nathi) |
| **Replay** | Bhutkal ni koi tarikh ane samay pasand karo (jem ke 9:45): te vakhte Stock list shu batavat (% badlav, sector breadth, 1D ane 15m streak, trend 15m/1H/4H/1D/1W mathi ketla up, volume ane RVOL), ane pachhi darek stock ketlo chalyo: e divas na close sudhi, +1, +3, +5 divas. Trend group pramane saransh (5/5, 4/5 ... ) jethi joi shakay ke kaya stock pachhi vadhu chalya. Fakt saved 15-minute candle (`intraday_cache/`, 15-min backtest e banave, ~2 varsh) thi; Dhan call nathi. "Show" dabavo to `replay.py` ~1 minute ma file banave (`reports/replay/`, chhelli 30 rakhe). 5m trend nathi kem ke 5-minute candle fakt 30 divas rahe. Aa itihas jova mate che, buy niyam nathi |

Live bhav Dhan Data API thi (market quote + option chain). **Website ane swing code koi order mukta nathi** — fakt analysis ane paper trading.
Salah nathi. Stop loss vagar trade nahi.

## Dhan keys kya rahe che

Fakt server par `/etc/stockdesk/env` ma (chmod 600). Code ke GitHub ma kyarey nahi. Namuno: [.env.example](.env.example).
`setup.sh` pehli vaar Client ID / Access Token puchhe che; pachhi website na **Token** page thi badli shakay.
Server par Nivesh (trade-pilot) hoy to `nivesh_sync.py` dar 30 minute token aapoaap le che.

## DigitalOcean droplet par install / update

Ubuntu, root tarike SSH karine:

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/kamdar18/stock-desk/main/install.sh)
```

Aa ek j line navo code lave che (`git pull`), jaruri software install kare che, service (systemd `stockdesk`) restart kare che
ane pehlo scan chalu kare che. Juno password, token ane paper trades rahe che.

Website: `http://SERVER_IP:8600` · Roj Som-Shukra 3:45 PM e aapoaap scan (G2 + swing + options + paper).

### Haath thi kaam

```bash
systemctl restart stockdesk                  # website restart
systemctl status stockdesk --no-pager        # chale che?
journalctl -u stockdesk -n 50 --no-pager     # website ni bhool
tail -n 80 /opt/stockdesk/logs/daily.log     # scan no log (website par "Logs" pan)
cd /opt/stockdesk && sudo -u stock ./run_daily.sh   # scan atyare j
cd /opt/stockdesk && sudo -u stock ./run_weekly.sh  # self-check + weekly report atyare j
```

### Telegram (marjiyat, haal bandh)

Telegram vagar badhu chale che: alert ane weekly report website par dekhay che. Pachhi kyarek joie to
`/etc/stockdesk/env` ma `TELEGRAM_BOT_TOKEN=` ane `TELEGRAM_CHAT_ID=` umerva, bot ne channel ma admin banavvo,
ane `sudo -u stock ./venv/bin/python telegram_notify.py test` thi test karvu.

```bash
tail -n 50 /opt/stockdesk/logs/live.log      # live alert no log
tail -n 50 /opt/stockdesk/logs/weekly.log    # weekly report no log
cd /opt/stockdesk && sudo -u stock ./venv/bin/python swing_backtest.py      # backtest atyare j
cd /opt/stockdesk && sudo -u stock ./venv/bin/python stock_list.py snap --force   # Stock list na bhav atyare j
cd /opt/stockdesk && sudo -u stock ./venv/bin/python stock_list.py streaks        # Stock list streak atyare j
cd /opt/stockdesk && sudo -u stock ./venv/bin/python stock_list.py frames --force # Stock list trend / 15m streak atyare j (pehli vaar ~5 minute)
cd /opt/stockdesk && sudo -u stock ./venv/bin/python replay.py 2026-11-20 09:45   # Replay ek tarikh/samay mate (website nu Show button pan aa j kare)
cd /opt/stockdesk && sudo -u stock ./run_weekly.sh                          # weekly report atyare j
```

### HTTPS (browser ma "Not secure" dur karva)

IP par sidhu HTTPS na male; ek domain/subdomain joie (jem ke `desk.example.com`).

1. Domain na DNS ma **A record** → droplet no IP.
2. Aa server par nginx pehle thi port 80 par che, etle navo server block (domain tamaru lakho):

```bash
cat > /etc/nginx/sites-available/stockdesk <<'EOF'
server {
    listen 80;
    server_name desk.example.com;
    location / {
        proxy_pass http://127.0.0.1:8600;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
EOF
ln -s /etc/nginx/sites-available/stockdesk /etc/nginx/sites-enabled/
nginx -t && systemctl reload nginx
apt-get install -y certbot python3-certbot-nginx
certbot --nginx -d desk.example.com
```

3. HTTPS chalu thai jay pachhi `/etc/stockdesk/env` ma `COOKIE_SECURE=1` umero ane `systemctl restart stockdesk`.
   Pachhi port 8600 bahar thi bandh karo (ufw chalu hoy to `ufw delete allow 8600/tcp`; DigitalOcean Cloud Firewall hoy to tya thi).
   Website `https://desk.example.com` par kholo.

## Laptop par

```bash
python dhan_screener.py scan | paper | check SYMBOL | backtest2
python swing.py scan      # 15-day swing + options (3:30 PM pachhi)
python swing.py paper     # be paper ledger update
python -m pytest -q tests # offline tests (internet ke keys vagar)
```

## Files

- `swing_rules.py` — swing + options na badha niyam (network vagar, tests sathe)
- `dhan_api.py` — Dhan Data API (quote, option chain) — fakt vanchvanu, order nahi
- `swing_data.py` — news (Google News), results date (Yahoo/NSE), company (Yahoo, screener.in)
- `swing.py` — scan + paper ledger (`paper_equity.csv`, `paper_options.csv`)
- `replay.py` — Replay tab (bhutkal ni tarikh no Stock list ane pachhi ni chal)
- `web.py` — website · `dhan_screener.py` — G2 scan (juno `buy` command badlyo nathi)
- `live_alerts.py` + `run_live.sh` — bajar vakhte dar minute SL / target / profit lock / trigger check (alert site par)
- `swing_backtest.py` — Equity swing na niyam no backtest (`reports/swing_backtest.json`)
- `sector_backtest.py` + `run_sectortest.sh` — Sector-first backtest (market → sauthi vadhu buying valo sector → e sector no majboot stock). 18 mahina par niyam pasand, chhella 6 mahina par check; pass = 40+ trade ane PF 1.2 upar. Fakt test: live alert ke paper trade ma kai badlav nahi. Chalavo: `sudo -u stock /opt/stockdesk/run_sectortest.sh` (result screen par, `logs/daily.log` ma ane `reports/sector_backtest.json` ma)
- `intraday_backtest.py` + `run_intradaytest.sh` — 15-minute backtest: 9:45 e market ane sector, pachhi pehli 15-min candle no high/low tute ane volume vadhare hoy tyare trade, 3:15 e square off. 18 mahina par pasand, chhella 6 mahina par check; pass = 40+ trade ane PF 1.2 upar. Fakt test. Chalavo bajar bandh thaya pachi: `sudo -u stock /opt/stockdesk/run_intradaytest.sh` (pehli vaar data download ~30-45 minute; result screen par, `logs/daily.log` ane `reports/intraday_backtest.json` ma)
- `breakout_backtest.py` + `run_breakouttest.sh` — Range breakout backtest (video chart na 5 point thi, aapna niyam): chhella 2 ke 4 kalak ni 1.5% ke 2% ni range, 15-min candle range high upar close thay tyare buy, SL range low, aadha 1R e ane baki 2R e, 3:15 e square off. Pehla fakt breakout, pachhi filter ek ek: 1D green, 15m uptrend (close > 20 EMA > 50 EMA), momentum (RSI 55+, MACD 0 upar), volume (RVOL 1.5x+), ane badha sathe. 18 mahina par pasand, chhella 6 mahina par check; pass = 40+ trade ane PF 1.2 upar. 15-min backtest no saved data vapre. Chalavo: `sudo -u stock /opt/stockdesk/run_breakouttest.sh` (Dhan vagar: `... run_breakouttest.sh --no-fetch`). Trade website > Chart > Range breakout ma. Fakt test: alert, pick ke paper trade ma badlav nahi.
- `breakout_v2.py` + `run_breakout2test.sh` — Range breakout version 2 (version 1 fail thayu: SL range low par hatu etle 1R bahu motu). Fakt aaj ni range (chhella 1 ke 2 kalak, 1% ke 1.5% ni), breakout candle na close par buy, SL e candle na low par (0.3% thi 3%). Tran exit sarkhave: aadha 1R e ane baki 1.5R e; trailing SL (1R pachhi SL high thi 1R niche chale ane kyarey niche na jay); aadha 1R e ane baki trailing SL par. Divas no ₹2,000 profit lock: badha trade sathe ₹2,000 thay e 15-minute close e badhu vechi do, e divase navo trade nahi (lock vagar pan sarkhave). ₹2,000 loss lock fakt sarkhamani line tarike. Stock: koi pan, ke 9:45 e top 3 sector na j. Divas na 2 trade ni maryada vagar darek filter ni sachi kasoti (avg R). 18 mahina par pasand, chhella 6 mahina par check; pass = 40+ trade ane PF 1.2 upar. Chalavo: `sudo -u stock /opt/stockdesk/run_breakout2test.sh` (Dhan vagar: `... run_breakout2test.sh --no-fetch`). Trade website > Chart > Breakout v2 ma. Fakt test: alert, pick ke paper trade ma badlav nahi.
- `option_check.py` + `run_optioncheck.sh` — Option data check: Dhan na expired options data (ATM thi 3 strike upar-niche) mathi ek stock option na ek divas na 15-minute candle lave ane ek j strike na candle batave. Chalavo: `sudo -u stock /opt/stockdesk/run_optioncheck.sh SWIGGY 2026-12-11 200 CALL`. Fakt jovanu: koi order nahi, alert ke paper trade ma badlav nahi.
- `option_backtest.py` + `run_optiontest.sh` — Option backtest: breakout v2 na chosen niyam na signal par (fakt option vala stock, divas na 2) stock ni najik na strike no najik mahina no 1 lot CE, 15-minute close e kharide. SL: stock breakout candle na low niche close thay. Trailing SL: chhella 1 ke 2 CE candle na low niche, fakt upar jay (entry thi ke CE 20% upar thay pachhi), ane trailing vagar pan sarkhave. Fix target (CE 20%, 30% ke 50% upar thay tyare vechvo) ane divas no ₹2,000 profit lock (divas na band thayela trade ₹2,000 thay pachhi navo trade nahi) pan sarkhave. 3:15 e square off. Kharch: darek baju 1% spread, ₹20 brokerage, STT, NSE, SEBI, stamp, GST. Aaj na lot size thi 1 lot no P&L, stock na P&L ni baju ma. 18 mahina par pasand, chhella 6 mahina par check. Option candle fakt signal na divas na, ek divas ek request (Dhan lambi range ma 400 aape che), `option_cache/` ma save thay; Dhan ni error save nathi thati, etle fari chalavta fari mange. Chalavo: `sudo -u stock /opt/stockdesk/run_optiontest.sh` (Dhan vagar: `... run_optiontest.sh --no-fetch`). Fakt test: koi order nahi.
- `entry_backtest.py` + `run_entrytest.sh` — Entry test: option breakout na paper niyam (CE 20% target, stock SL, 3:15 square off) par hal ni entry (breakout candle na close e) sathe be badlav sarkhave: (1) breakout candle range high thi X% (0.3/0.5/0.7/1.0) thi vadhare upar close aape to trade nahi; (2) pullback: range high thi T% (0.1/0.3/0.5) ni andar 15-minute close aave tyare j kharido, 30 ke 60 minute raah, stock SL pela aave ke samay jaay to trade nahi. E j signal, e j `option_cache/`, e j 18 mahina / 6 mahina. Dhan call nathi. Chalavo: `sudo -u stock /opt/stockdesk/run_entrytest.sh`. Fakt test: paper trade ma badlav nahi.
- `rvol_backtest.py` + `run_rvoltest.sh` — RVOL test: option breakout na paper niyam (CE 20% target, stock SL, 3:15 square off) par hal ni entry (volume ni koi sharat nathi) sathe volume ni sharat sarkhave. Be RVOL: breakout candle nu volume, ane 9:15 thi breakout candle sudhi nu aaj nu volume, banne chhella 20 divas na same samay sathe; level 1.0x, 1.5x, 2.0x. Be rite: (1) Skip: e j signal, RVOL ochhu hoy to trade nahi (2 ma thi ek signal vaprai jay); (2) Filter: ochha RVOL valo breakout signal j nahi, 2 signal biji breakout ne male (navi stock-divas na option data Dhan mathi aave, `option_cache/` ma save; `--no-fetch` thi Dhan vagar). E j 18 mahina / 6 mahina. Chalavo bajar bandh thaya pachi: `sudo -u stock /opt/stockdesk/run_rvoltest.sh`. Fakt test: paper trade ma badlav nahi.
- `ema_backtest.py` + `run_ematest.sh` — EMA test: option breakout na paper niyam par, call kharidti vakhte (breakout candle na close par) call no bhav potana 15-minute EMA 20 upar hoy to j kharidvo, ke EMA 20 ane EMA 50 banne upar hoy to j. Banne Skip rite (e j signal, EMA niche hoy to trade nahi), hal na niyam par ane day RVOL 2x filter par. EMA mate signal divas na aagla 2 bajar divas na call candle pan Dhan mathi aave (`option_cache/prev/`, monthly expiry pahela no divas hoy to aavta mahina no contract). E j 18 mahina / 6 mahina. Chalavo bajar bandh thaya pachi: `sudo -u stock /opt/stockdesk/run_ematest.sh`. Fakt test: paper trade ma badlav nahi.
- `open_backtest.py` + `run_opentest.sh` — Open test (Powerbulls video mathi): option breakout na paper niyam par, breakout candle na close vakhte aaj na 9:15 open thi maap: stock potana open upar hoy to j, ardha thi vadhu stock open upar hoy (market) to j, stock no sector open thi upar hoy to j, sector top 3 ma hoy to j, ane traney sathe. Je breakout check ma fail thay e signal j nathi, etle divas na 2 trade aagla pass thata breakout ne male. Hal na niyam par ane day RVOL 2x filter par, e j 18 mahina / 6 mahina. Chalavo bajar bandh thaya pachi: `sudo -u stock /opt/stockdesk/run_opentest.sh`. Fakt test: paper trade ma badlav nahi.
- `first_candle_backtest.py` + `run_firstcandletest.sh` — First-candle test (Hardik na reel mathi, 22 Dec 2026): roj F&O stock ma No. 1 top loser (gai kaal na close thi) ni pehli 1-minute candle (9:15-9:16) open thi niche close thay (lal) to najik mahina no ATM PUT 9:16 na open e, SL e candle no high (stock upar jaay to); No. 1 top gainer ni pehli candle lili hoy to ATM CALL, SL e candle no low. Je thay e 9:30 e bandh. Sathe nafa nu target pan (Hardik, 22 Dec): 1 lot par kharch pachhi ₹700, ₹1,000 ke ₹2,000 nafo thay (option ni 1-minute high e bhav sudhi pahonche) e j minute e bandh; SL ane 9:30 chalu. SL ane target ek j minute ma aave to SL ganay. Sathe fixed rupee SL (Hardik, 22 Dec): 1 lot par kharch pachhi ₹500/₹700/₹1,000 nuksan thay (option ni 1-minute low e bhav sudhi aave) to bandh, target sathe jodi: SL 500/T 700, SL 700/T 700, SL 1,000/T 1,000, SL 700/T 1,400, SL 1,000/T 2,000, ane SL 1,000 target vagar. Candle no SL pan chalu, je pehlu aave e. Darek line ma saraasari win/loss, ane gala na be bhag nu PF; banne bhag ma PF 1.3 upar (20+ trade) `<<`. No. 1 no rang ulto hoy to e divase e baju trade nahi. Be rite rank (9:15 open thi, ane 9:16 pehli candle na close thi) ane be rite SL (1-minute high/low touch thay to e minute na option low par, ane 1-minute close par) sathe sarkhave. PUT, CALL ane banne alag: trades, win %, P&L, PF, sauthi kharab divas, max drawdown, trade vagar na divas, chhella 6 mahina alag. Kharch option backtest jevo (1% spread darek baju, brokerage, STT...), aaj na lot size no 1 lot. Data Dhan mathi (stock 1-minute fakt 9:15-9:30 ane daily close, option 1-minute ATM ane 2 strike upar-niche), `firstcandle_cache/` ma save. Chalavo bajar bandh thaya pachi: `sudo -u stock /opt/stockdesk/run_firstcandletest.sh` (pehli vaar lambu; Dhan vagar: `... --no-fetch`; ochho itihas: `... --days 365`). Result screen par ane `reports/first_candle_backtest.json` ma. Fakt test: koi order nahi, paper trade ma badlav nahi.
- `opening_fade_backtest.py` + `run_fadetest.sh` — Opening-fade test (Hardik no LUPIN trade, 22 Dec 2026): first-candle test ma reel no niyam nuksan ma aavyo, etle aa ulTu chakase. 9:15 na open thi F&O top loser ni pehli 1-minute candle lili hoy ane pachhi 9:20 sudhi koi candle pehli candle na open niche (niyam A) ke low niche (niyam B) close aape to aavti minute na open e najik mahina no ATM PUT; top gainer ni pehli candle lal ane pachhi open upar (A) ke high upar (B) close to ATM CALL. SL: 9:15 thi signal candle sudhi no sauthi uncho high (PUT) / sauthi nicho low (CALL), stock e aDe to e minute na option low par. Exit 9:30 ke 10:00, ane ₹700/₹1,000/₹2,000 target ane first-candle test jeva fixed rupee SL sathe pan. Fakt No. 1 stock ane top 3 banne rite (stock divas ma 1 trade). Darek mate PUT, CALL ane banne: trades, win %, PF, P&L, sauthi kharab divas, ane gala na be bhag (pehlu varas / bijo varas) nu PF; banne bhag ma PF 1.3 upar (20+ trade) hoy e `<<` thi dekhay. Data `firstcandle_cache/min_to10/` ane `opt_to10/` ma (stock ane option 9:15-10:00). Chalavo: `sudo -u stock /opt/stockdesk/run_fadetest.sh` (pehli vaar lambu, Ctrl+C pachhi fari chalavta aagal vadhe; pachhi `--no-fetch`). Fakt test: koi order nahi, paper trade ma badlav nahi.
- `stock_picks_backtest.py` + `run_pickstest.sh` — Daily stock picks test (Hardik, 22 Dec 2026): roj aakha bajar mathi stock shodhi aape eva niyam pehla juna data par chakase. Fakt equity (option nahi), niyam pehle thi nakki (data par tune nathi karya), Nifty 500. **Intraday** (15-minute candle, `intraday_cache/`, ~2 varas; long ane short ulTa, sector aaj na open thi top 3 / bottom 3 ane ardha thi vadhu stock open upar / niche): I1 opening range breakout (11:00 sudhi pehli 15-min candle na high upar close, day RVOL 1.5x, SL pehli candle no low); I2 VWAP pullback (10:00-13:00, VWAP upar hato, candle VWAP sudhi aavi pachhi upar lili close, RVOL 1.5x, SL e candle no low); I3 gai kaal na high no breakout (13:00 sudhi, pehla na badha close niche, RVOL 2x, SL candle no low). Signal candle na close e entry, target 2R, 15:15 e bandh, SL 0.3%-2%, ₹1,000 risk, max ₹1 lakh, 0.08% darek baju, divas na 3. **Swing** (daily candle, 3:45 PM na scan no data, ~3 varas, fakt long, ₹50+ ane ₹5 cr+ turnover): S1 20 EMA sudhi pullback (50 DMA > 200 DMA, chadhto 50 DMA, lili candle, 10 divas); S2 20 divas na high no breakout 1.5x volume sathe (Nifty 50 DMA upar, 15 divas); S3 NR7 uptrend ma (5 divas). Bije divase signal na high upar buy-stop, target 2R, SL 1%-8%, ₹1,000 risk, max ₹50,000, 0.15% darek baju, divas na 3 nava. Darek mate trades, mahine ketla, win %, avg win/loss, PF, P&L, max drawdown, sauthi kharab divas, chhella 6 mahina, ane gala na be bhag nu PF; banne bhag ma PF 1.3 upar (20+ trade) hoy e `<<`. Chalavo bajar bandh thaya pachi: `sudo -u stock /opt/stockdesk/run_pickstest.sh` (15-minute data Dhan vagar: `... --no-fetch`). Result screen par ane `reports/stock_picks_backtest.json` ma. Fakt test: koi order nahi, paper trade ke website ma badlav nahi; daily picks list pachhi, fakt pass thayela niyam thi.
- `breakout_paper.py` + `run_breakoutpaper.sh` — Option breakout paper trading (fakt kagal par, koi order nahi; juna alert, pick ane paper trade ma badlav nahi). Bajar vakhte dar minute (cron): breakout v2 signal (60 minute range, range 1.5% sudhi, 14:30 sudhi, fakt option vala stock, divas na 2) aave tyare najik mahina no ATM CE live ask par (expiry 7 divas ke ochhi dur hoy to aavta mahina no). Bid ane ask vachche 2% thi vadhu farak hoy (backtest ma darek baju 1%) to trade nahi, ane karan nondhay. Trade intraday che, backtest ni jem (14 Dec e ek divas expiry sudhi rakhyo hato, pachi pachu intraday). Exit live bid par: middle bhav 20% upar (TARGET), stock ni 15-minute candle breakout candle na low niche close (SL), 3:15 (EOD), ke website par Sell button (MANUAL, fakt paper). 3:15 no close chukay jay (3:25 pachi ke bije divase hju khulo hoy) to e divas na 3:15 na option bhav par bandh thay (Dhan ni 1-minute candle mathi). Aaj na lot size no 1 lot, kharch pachhi. Ledger `reports/breakout_paper.json`; jovo: `/opt/stockdesk/run_breakoutpaper.sh show`. Website par **Option paper** tab ma pan dekhay (fakt vanchva mate): khula trade, aaj na trade ane P&L, divas pramane running total, win %, PF, exit karan ane spread mate chhodela signal (`option_paper_view.py`). 15-minute candle Stock list na `tf_cache/` mathi aave.
  Sathe **Day RVOL 2x test** (bijo paper ledger `reports/breakout_paper_rvol.json`, chalu niyam ma koi badlav nahi): e j niyam, pan stock no pahelo breakout tyare j signal jyare 9:15 thi breakout candle sudhi nu divas nu volume chhella 20 divas na e j samay na average karta 2 guna ke vadhu hoy (RVOL backtest ma unseen 6 mahina PF 1.62 thi 1.74). Ochha volume valo breakout signal nathi, etle divas na 2 trade pachhi na pass thata breakout ne male. Banne ledger ek j cron ma dar minute chale, ek no error bija ne rokto nathi. Option paper tab ma chalu niyam ni niche dekhay, upar test sharu thayo tyar thi banne ni sarkhamani. Jovo: `/opt/stockdesk/run_breakoutpaper.sh show rvol`.
  Sathe **Sector top 3 test** (trijo paper ledger `reports/breakout_paper_sector.json`, chalu niyam ane RVOL test ma koi badlav nahi): e j niyam, pan stock no pahelo breakout tyare j signal jyare breakout candle na close vakhte stock no sector aaj na 9:15 open thi sauthi vadhu chadela 3 sector ma hoy (sector = `nifty500.csv` na Industry, sector na Nifty 500 stock no saro average, 5 ke vadhu stock). Open backtest ma unseen 6 mahina PF 1.62 thi 1.92. Top 3 bahar no breakout signal nathi, etle divas na 2 trade pachhi na pass thata breakout ne male. E j cron ma dar minute chale. Website par alag **Sector top 3 paper** tab: test sharu thayo tyar thi chalu niyam sathe sarkhamani, khula trade, Sell button ane aaj na top 3 bahar na breakout. Jovo: `/opt/stockdesk/run_breakoutpaper.sh show sector`.
  **Since 17 Dec line** (Hardik, 18 Dec 2026): Option paper ane Sector top 3 paper banne tab ni upar ek line ma traney test sathe: "Since 2026-12-17 (closed trades, after charges) · current rule · day RVOL 2.0x test · sector top 3 test", darek na trade, kharch pachhi P&L ane PF. Emaa fakt 17 Dec ke pachhi bandh thayela trade gane (`option_paper_view.SINCE`). Koi juno trade ledger mathi kadhyo nathi, ane tab na baki aankda (Total P&L, win %, PF, divas pramane) pela jem badha trade gane.
- `weekly_report.py` + `run_weekly.sh` — shanivar no report · `telegram_notify.py` — Telegram (marjiyat)
