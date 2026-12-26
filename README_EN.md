<div align="center">

<img src="assets/app_icon.png" alt="QQmusic-Smart-Sorter Logo" width="128" />

# QQmusic-Smart-Sorter · QQ 音乐智能理歌台

**Turn mixed QQ Music personal playlists into seamless, radio-grade listening flows**

AI handles only music understanding & tagging; deterministic mathematical algorithms perform global sequence optimization — **100% lossless (zero dropped or duplicated tracks, zero LLM hallucination)**, synced in-place back to QQ Music cloud across mobile and desktop apps (pairs great with official Automix).

[![Download: Windows & macOS](https://img.shields.io/badge/Download-Windows%20%7C%20macOS%20Standalone-0e5a44.svg)](https://github.com/GXXSqly/QQmusic-Smart-Sorter/releases/latest)
[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-157d5e.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776ab.svg)](pyproject.toml)
[![Platform: Windows & macOS](https://img.shields.io/badge/Platform-Windows%20%7C%20macOS-b54522.svg)](#quick-start)
[![Local-First](https://img.shields.io/badge/Local--First-127.0.0.1%20Only-52635c.svg)](#why-qr-is-safe)

[简体中文](README.md) | **English** · [What's new in v0.2.0](docs/releases/v0.2.0.md#english)

[⬇️ Standalone Download](#quick-start) · [🎬 18s Demo](#demo-preview) · [🔐 Why QR Login Is Safe](#why-qr-is-safe) · [🧪 Real-Data Proof](#algorithm-proof) · [📸 UI Gallery](#ui-gallery) · [🎮 Offline Sandbox](#offline-demo)

</div>

---

<a id="demo-preview"></a>

## 🎬 See What It Does in 18 Seconds

The official QQ Music app only offers static sorting by added time, title, or artist. Once you keep adding tracks over time, playlists quickly turn into jarring mood whiplash — jumping straight from driving rock into hushed late-night guzheng ballads.

**QQmusic-Smart-Sorter** ships as a lightweight **warm-oat localhost Web Studio (zero npm build · <100 MB RAM · ~1s console-free launch)** where you can preview 7 deterministic listening modes in milliseconds, drag-and-drop tracks with live recalculation, inspect non-circular objective proof metrics, and sync back to QQ Music cloud behind 4 safety locks:

<p align="center">
  <img src="docs/images/studio-demo.gif" alt="18-second interactive walkthrough of QQmusic-Smart-Sorter Studio" width="96%" />
</p>

<a id="offline-demo"></a>

> 🎮 **Want to try the UX & sorting engine offline before signing in?**
> ```bash
> # Standalone package: double-click "零账号体验演示.bat" on Windows, or run --demo on macOS
> # Source install:
> qmss ui --demo
> ```
> **0 QQ Music account · 0 API key · 0 internet required** — Ships with 4 zero-privacy public demo playlists (headlined by **12 pure-Mandarin hit Chinese drama OST tracks** built from genuine public QQ Music metadata & real 768-dim Gemini embeddings, plus mixed multi-version, `+2 new songs` incremental insert, and Favorites demos). Everything runs in an ephemeral isolated temp directory that cleans up on exit and never touches real data or your OS keychain.

---

<a id="why-qr-is-safe"></a>

## 🔐 Why Is Local QR Login Safe? (Full Architecture Transparency)

Whenever an open-source tool asks for WeChat / QQ QR sign-in, skepticism is healthy: *"Will my account cookie go to the author's server or an AI API? Will scanning immediately overwrite or delete my playlists?"*

Here is the exact, auditable data flow behind the scenes:

```mermaid
flowchart LR
    Phone["📱 Mobile WeChat / QQ Scan"] -->|Direct Official Auth| QQ["🎵 Official QQ Music Servers"]
    Local["💻 Your Machine 127.0.0.1:8799\n(No Author Server · No Third-Party Relay)"] <-->|Direct Point-to-Point| QQ
    Local -->|Encrypted OS Vault Only\nNo Plaintext · Never Sent to Browser| Keychain["🔐 Windows Credential Manager /\nmacOS Keychain"]
    Local -->|May send track metadata and up to 4 related playlist titles\nUp to 140 lyric characters when enabled\nNever sends login credentials| AI["✨ Optional AI Engine / Offline Native Mode"]
```

| Common Concern | Actual Auditable Mechanism |
| :--- | :--- |
| **1. Does any author or relay server see my account?** | **No intermediary server exists.** The backend binds strictly to loopback **`127.0.0.1`** (unreachable from LAN or internet). QR sessions are initiated directly from your machine to official QQ Music endpoints (see [`auth/qr_login.py`](src/qqmusic_smart_sorter/auth/qr_login.py) and [`qqmusic/client.py`](src/qqmusic_smart_sorter/qqmusic/client.py)). |
| **2. Does it see my password or store plaintext cookies?** | **Never touches your password.** Only the temporary session token is stored inside your OS native encrypted vault (Windows Credential Manager / macOS Keychain): **never written to plaintext files, never returned to browser JS, and never sent to any AI provider** (analysis can include track metadata, up to 140 lyric characters and four related playlist titles). You can sign out anytime with one click (see [`auth/keyring_store.py`](src/qqmusic_smart_sorter/auth/keyring_store.py)). |
| **3. Can scanning immediately alter or delete my playlists?** | **100% read-only after login, and delete APIs are never invoked on user playlists.** Cloud writes happen only when you explicitly confirm sync via QQ Music's in-place reorder API `SeqSonglist`, guarded by **4 safety locks**: live cloud refetch asserting exact track count & multiset equality → mandatory pre-write JSON snapshot in `snapshots/` → post-write read-back verification → preview and confirm any membership differences before restoring order. Deleted songs cannot be recovered (see [`services/playlist_service.py`](src/qqmusic_smart_sorter/services/playlist_service.py)). |
| **4. How can I verify this myself?** | The entire codebase is **GPL-3.0 open source**, compact, modular, and guarded on CI by [`scripts/audit_privacy.py`](scripts/audit_privacy.py). You can inspect the source, monitor outbound network connections, or test on a fresh 5-track throwaway playlist first. |

---

<a id="algorithm-proof"></a>

## 🧪 Why Trust This Sorting Algorithm? (Not an LLM Wrapper)

Directly asking an LLM to "sort this playlist" frequently drops tracks, duplicates songs, hallucinates order, and gives no verifiable proof of improvement. Our architecture enforces a strict separation: **AI only understands & tags individual tracks; deterministic graph/permutation math computes the exact global bijection**, verified by **non-circular external metrics**.

### 1. Instant Visual Proof: 100% Real Pure-Mandarin Hit Drama OST Emergence

To avoid both "multi-language easy-mode shortcuts" and fabricated synthetic numbers, our `--demo` flagship playlist uses **12 widely known pure-Mandarin tracks** across 4 recent hit Chinese dramas (**3 tracks each, 11 distinct artists/bands, 100% Mandarin**), round-robin interleaved (0 adjacent same-drama pairs) before running our production engine:

- **100% real API data (zero fabrication)**: Official genre, tags, BPM, similar-song graph, and public playlist co-occurrence come straight from QQ Music's public catalog; music profiles & 768-dim semantic embeddings were generated live by `gemini-4-neon` + `gemini-embedding-2` (shipped in [`demo_ost_real_data.json`](src/qqmusic_smart_sorter/services/demo_ost_real_data.json) with copyrighted lyrics stripped).
- **Three anti-cheating real-world proofs**:
  1. **Zero language shortcut**: Every single track is **Mandarin (`国语`)** (`language_switches: 0 → 0`).
  2. **Zero album-name shortcut**: All 3 tracks from *Joy of Life* (*庆余年*) come from 3 separate single albums spanning 5 years (`《借过一下》` 2024, `《一念一生》` 2019, `《余年》` 2019) by 3 different singers (Zhou Shen, Li Jian, Xiao Zhan), yet still cluster intact at `#10 → #11 → #12`.
  3. **Zero artist-name shortcut**: **Yisa Yu (郁可唯)** sang both *Lost You Forever* (`#1`) and *Meet Yourself* (`#4`) — the engine did not lazily glue same-singer tracks together, instead placing each into its matching musical atmosphere.

> **Engineering honesty note**: There is **zero hardcoded rule** grouping tracks by drama or album title. In larger real-world playlists, tracks from different dramas with genuinely close vibes may naturally blend together — achieving intact **3+3+3+3** cyclic clustering here purely from the 4-way fusion matrix shows the model captures genuine sonic texture and audience co-occurrence.

| Rank | Interleaved Input (0 same-drama pairs · 2 hard energy jumps) | Sorted `Smooth Flow` (Zero drama rules · Natural 3+3+3+3 loop) |
| :---: | :--- | :--- |
| **#1** | *Yi Nian Yi Sheng* · Li Jian (*Joy of Life*, E 4.8, 105 BPM) | 🏮 ***Chang Xiang Si*** · **Yisa Yu** (*Lost You Forever* · Xianxia ballad · E 4.2 · 59 BPM) |
| **#2** | *Ren Xing* · Mayday (*The First Frost*, Pop Rock, E 6.5) | 🏮 ***Deng Bu Dao De Deng Dai*** · **Tan Jianci** (*Lost You Forever* · Melancholic gufeng · E 4.8) |
| **#3** | ⚡ *Yao Lan Yao* · Sisi & Fan (*Meet Yourself*, Folk, E 2.5, 84 BPM) | 🏮 ***Wan Wu Bu Ru Ni*** · **Jason Zhang** (*Lost You Forever* · Sweeping OST ballad · E 6.2 · 80 BPM) |
| **#4** | ⚡ *Wan Wu Bu Ru Ni* · Jason Zhang (*Lost You Forever*, E 6.2, 80 BPM) | 🍃 ***Qu You Feng De Di Fang*** · **Yisa Yu** (*Meet Yourself* · Healing ballad · E 3.8 · 65 BPM) |
| **#5** | *Yu Nian* · Xiao Zhan (*Joy of Life*, E 5.2, 98 BPM) | 🍃 ***Yao Lan Yao*** · **Sisi & Fan** (*Meet Yourself* · Indie folk · E 2.5 · 84 BPM) |
| **#6** | *Xiang Qing Tian Xiang Yu Tian* · Silence Wang (*The First Frost*, E 5.5) | 🍃 ***Hao Hao De*** · **Saji** (*Meet Yourself* · Warm light folk · E 4.2 · 84 BPM) |
| **#7** | *Qu You Feng De Di Fang* · Yisa Yu (*Meet Yourself*, E 3.8, 65 BPM) | 🌙 ***Zhi Zai Jin Ye*** · **Mao Buyi** (*The First Frost* · Urban folk ballad · E 3.6) |
| **#8** | *Deng Bu Dao De Deng Dai* · Tan Jianci (*Lost You Forever*, E 4.8) | 🌙 ***Xiang Qing Tian Xiang Yu Tian*** · **Silence Wang** (*The First Frost* · Sweet pop · E 5.5) |
| **#9** | ⚡ *Jie Guo Yi Xia* · Zhou Shen (*Joy of Life*, E 6.2) | 🌙 ***Ren Xing*** · **Mayday** (*The First Frost* · Pop rock · E 6.5) |
| **#10** | ⚡ *Zhi Zai Jin Ye* · Mao Buyi (*The First Frost*, E 3.6) | ⚔️ ***Jie Guo Yi Xia*** · **Zhou Shen** (*Joy of Life* · Solo single · E 6.2) |
| **#11** | ⚡ *Hao Hao De* · Saji (*Meet Yourself*, E 4.2, 84 BPM) | ⚔️ ***Yi Nian Yi Sheng*** · **Li Jian** (*Joy of Life* · Solo single · E 4.8 · 105 BPM) |
| **#12** | ⚡ *Chang Xiang Si* · Yisa Yu (*Lost You Forever*, E 4.2, 59 BPM) | ⚔️ ***Yu Nian*** · **Xiao Zhan** (*Joy of Life* · Solo single · E 5.2 · 98 BPM) 🔁 → **#1** |

<p align="center">
  <img src="docs/images/studio-ost-table.png" alt="Sorted 12-track pure-Mandarin OST table showing 3+3+3+3 natural clustering" width="96%" />
</p>

### 2. Non-Circular Empirical Sort Proof

Instead of only quoting an internal score (`0.564 → 0.662`, `+17.5%`), the built-in **Sort Proof** panel evaluates **6 independent external metrics** and displays the **Top 3 most jarring original transitions** side-by-side with their new post-sort neighbors:

- **Hard energy jumps (`ΔEnergy ≥ 3.5`)**: `2 → 0` (avg step `1.64 → 1.18`, max step `4.0 → 2.4`)
- **Official QQ Music BPM span**: `15.7 → 10.2 BPM` (`-5.5 BPM` across 7/12 BPM-tagged tracks)
- **Official QQ Music similar-song / hot-playlist co-occurrence**: `4 → 7 / 11` (`36.4% → 63.6%`)
- **Release era span**: `2.2 → 0.7 yrs` · **Language**: `Mandarin 0 → 0` · **Top 3 jarring cuts**: **3/3 separated**

<p align="center">
  <img src="docs/images/studio-sort-proof.png" alt="Full empirical sort proof panel with 6 objective metrics and top-3 before/after transitions" width="90%" />
</p>

### 3. Architecture & 4-Way Fusion Similarity Matrix

```mermaid
flowchart LR
    A["QQ Music Official Native Signals\nGenre · Cleaned Labels · BPM · Similar Graph · Hot Playlists"] --> C["4-Way Similarity Matrix S(i,j)\n40% Semantic Embedding · 30% Musical Attributes & Octave BPM\n20% Official Graph · 10% Language / Era / Version"]
    B["AI Tagging & Embeddings Only\nGemini 4 Neon / OpenAI / Zero-Key Native\nGlobal SQLite Permanent Cache"] --> C
    C --> D["Deterministic Permutation Engine\n7 Modes · Exact O(1) Cyclic 2-Opt/Or-Opt\nBijection Invariant: 0 Drops, 0 Duplicates"]
    D --> E["4-Lock In-Place Cloud Sync\nLive Multiset Check → Pre-Write JSON Snapshot\n→ SeqSonglist → Read-Back Verify"]
```

| Signal Source | Default Weight | Details |
| :--- | :---: | :--- |
| **AI Semantic Embeddings** | **40%** | `gemini-embedding-2` (768-dim) or OpenAI embeddings; auto-degrades to bilingual 2-3 gram TF-IDF in zero-key mode |
| **Musical Attributes + Octave-Aware BPM** | **30%** | Euclidean distance over `(energy, valence, tempo_feel, acousticness)` + octave-aware official BPM (matches 70↔140 half-time bridges) |
| **QQ Music Official Graph & Co-Occurrence** | **20%** | Direct official similar-song edges + Jaccard neighbor overlap + shared public hot playlists (redistributed gracefully when absent) |
| **Language, Era & 8-Class Version Texture** | **10%** | Language continuity + release-year decay + fine-grained Original / Original Live / Cover Live / Duet Live / Cover / Remix / Acoustic / Instrumental detection |

> 📊 **Offline Multi-Language Benchmark**: Across 3 real cached cross-language playlists (91 tracks) comparing 8 weight combinations, `40/30/20/10` sits on the balanced Pareto frontier — cutting hard energy jumps by **67%**, average energy step by **43.5%**, and language hard-cuts by **71.4%**, while lifting official QQ Music graph/playlist co-occurrence hits from **31.8% → 80.7%** (outperforming pure-embedding `100/0/0/0`).

---

<a id="ui-gallery"></a>

## 📸 UI Walkthrough & Full Scenario Gallery

<p align="center">
  <img src="docs/images/studio-overview.png" alt="Warm-oat Web Studio overview with energy/valence comparison curves" width="96%" />
</p>

<table>
  <tr>
    <td width="50%" valign="top">
      <p align="center"><img src="docs/images/studio-compare-modes.png" alt="Compare all 6 listening modes side by side" width="100%" /></p>
      <p align="center"><strong>① 1-Second 6-Mode Side-by-Side Comparison</strong><br/><sub>Compare smoothness, weakest seam, loop bridge, and track skeletons in one modal</sub></p>
    </td>
    <td width="50%" valign="top">
      <p align="center"><img src="docs/images/studio-incremental-new.png" alt="Incremental insert for newly added tracks" width="100%" /></p>
      <p align="center"><strong>② Incremental Insert for Newly Added Songs</strong><br/><sub>Timestamp fingerprint patrol spots new additions and slots them in without disturbing existing flow</sub></p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <p align="center"><img src="docs/images/studio-qr-auth.png" alt="Built-in 3-channel QR sign-in modal" width="100%" /></p>
      <p align="center"><strong>③ Built-In WeChat / QQ / App QR Sign-In</strong><br/><sub>Direct <code>127.0.0.1</code> auth with multi-account isolation and encrypted OS keychain storage</sub></p>
    </td>
    <td width="50%" valign="top">
      <p align="center"><img src="docs/images/studio-settings.png" alt="Visual AI engine settings and live connectivity test" width="100%" /></p>
      <p align="center"><strong>④ Visual AI Settings + Live Connectivity Probe</strong><br/><sub>Switch between Zero-Key Native, Gemini, Vertex AI, or OpenAI-compatible/local models anytime</sub></p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <p align="center"><img src="docs/images/studio-apply-lock.png" alt="4-lock cloud sync confirmation dialog" width="100%" /></p>
      <p align="center"><strong>⑤ 4-Lock Cloud Sync Confirmation</strong><br/><sub>Never writes silently; verifies exact multiset & creates a JSON backup before syncing (including My Favorites)</sub></p>
    </td>
    <td width="50%" valign="top">
      <p align="center"><img src="docs/images/studio-snapshots-undo.png" alt="Snapshot history and order restoration" width="100%" /></p>
      <p align="center"><strong>⑥ Snapshot History & Order Restoration</strong><br/><sub>Only the order of remaining tracks can be restored. Preview and confirm membership changes. Deleted songs cannot be recovered.</sub></p>
    </td>
  </tr>
</table>

---

<a id="quick-start"></a>

## 🚀 Quick Start (Zero-Python Standalone Bundles or Source)

> Focused on desktop listening on **Windows** and **macOS** (both standalone packages real-device verified).

### Option 1 (Recommended · Zero Python Required): Standalone Desktop Packages

Download the latest release from [**GitHub Releases**](https://github.com/GXXSqly/QQmusic-Smart-Sorter/releases/latest) — first launch with no API key automatically defaults to **Zero-Key Native Mode**, ready to sort immediately after QR sign-in:

#### 🪟 Windows x64 Portable (`.zip`)
1. Unzip `QQMusicSmartSorter-v*-Windows-x64.zip` anywhere (portable, no registry writes);
2. Double-click **`零账号体验演示.bat`** to try the offline sandbox, or **`QQ音乐智能理歌台.exe`** to open the Studio (zero console window; auto-exits ~14s after closing all browser tabs);
   - *Note*: For unsigned open-source binaries, if Windows SmartScreen prompts "Unknown publisher", click **More info → Run anyway**;
   - Data stays portable inside `data/` and `snapshots/` next to the exe (automatically falls back to `%LOCALAPPDATA%\QQmusic-Smart-Sorter` if placed in read-only `Program Files`).

#### 🍎 macOS Apple Silicon (`.dmg`)
1. Open `QQMusicSmartSorter-v*-macOS-arm64.dmg` and drag **`QQ 音乐智能理歌台.app`** into **`Applications`**;
2. Because this free open-source build is not notarized with a paid Apple Developer ID, clear the download quarantine attribute once in Terminal before first launch:
   ```bash
   xattr -cr "/Applications/QQ 音乐智能理歌台.app"
   ```
3. Double-click **`QQ 音乐智能理歌台.app`** in Applications (click **Always Allow** when macOS prompts for Keychain access on first sign-in; data is safely stored in `~/Library/Application Support/QQmusic-Smart-Sorter` and preserved across upgrades).
   - *Offline sandbox*: `"/Applications/QQ 音乐智能理歌台.app/Contents/MacOS/QQMusicSmartSorter" --demo`

### Local upgrades and recovery

Before upgrading an existing library to v6, the app backs up SQLite including committed WAL pages and checks the copy. This includes v4 and v5 databases with an operations table. Pending writes are scoped to the account, directory and playlist identity. Reusing a directory preserves older records and snapshots without blocking the new playlist. A failed backup stops migration. Treat files such as `*.before-operations-v4-*.bak` in the data directory as private.

For recovery, stop all web and CLI instances. Preserve the entire current data directory, WAL, SHM and snapshots. Copy a verified backup into an empty data directory under its original database name and inspect it with the matching app version. Keep newer journal files separate. Restoring a local backup cannot undo cloud changes. Later pending operations may be missing from it. Keep the newer database and verify the cloud order in read-only mode before taking any further action.

Reload old tabs after upgrading. Directory and preview requests carry the versions displayed in the browser. Select the playlist again after an account or configuration change. Unowned playlists are available only for local viewing. With an exact baseline the CLI ignores `--new-count`. A missing catalog entry pauses previews while preserving history and snapshots. Check the cloud catalog again before reloading the playlist.

### Optional: Upgrade AI Understanding in Top-Right `⚙` Settings

| Option | Cost / Setup | Best For | Configuration |
| :--- | :--- | :--- | :--- |
| **Path A: Zero-Key Native (`native_only`)** | **Free / Zero setup** | Instant out-of-the-box use (standalone default) | Uses QQ Music official genre, labels, BPM, and similarity graph |
| **Path B: BYOK · Gemini** (Recommended) | Ultra-low (permanent SQLite cache; < $0.10 per 100 tracks) | Maximum transition finesse & 8-class version accuracy | Get a `GEMINI_API_KEY` from [Google AI Studio](https://aistudio.google.com/apikey) (`gemini-4-neon` + `gemini-embedding-2`; Vertex AI also supported) |
| **Path C: BYOK · OpenAI-Compatible / Local** | Flexible | DeepSeek / OpenAI / Qwen / Ollama / local LLMs | Enter `Base URL`, model name, and optional key in Web Settings |

### Option 2 (Developers / CLI): Run from Source (Python 3.11+)

<details>
<summary>Expand source install (`uv` / `pip`), CLI cheat sheet, and local packaging commands</summary>

```bash
git clone https://github.com/GXXSqly/QQmusic-Smart-Sorter.git
cd QQmusic-Smart-Sorter

# Recommended: reproducible install locked to uv.lock (Windows / macOS)
uv sync --locked --python 3.12 --all-extras

# Run full offline engineering & privacy quality checks
uv run python scripts/check_all.py
```

Fields saved in the web settings are listed in `QMSS_SAVED_FIELDS` in the local configuration. They take precedence over matching process variables on restart and in the CLI. Clearing a key leaves the system environment unchanged. Refresh older windows after settings change.

Library backfills cover either tracks linked to this account or the whole shared library. Search filters and paging affect display only. Confirm the service, scope and count before starting. Changes to the account, configuration or target tracks require fresh confirmation.

Web and CLI processes using the same data directory share the lyrics setting. Turning it off stops old tasks before their next request. Requests already sent cannot be recalled. Use Web settings to enable lyrics again.

Re-save older OpenAI-compatible keys in Web settings to bind them to the service URL. For manual setup, supply `QMSS_OPENAI_API_KEY` and `QMSS_OPENAI_KEY_ENDPOINT` in the same source. Set the latter to the full `QMSS_OPENAI_BASE_URL`, including its path. Unbound keys are ignored.

```bash
qmss ui                                     # Launch localhost Web Studio (127.0.0.1:8799)
qmss ui --demo                              # Launch zero-account offline demo sandbox
qmss login --method wx                      # Terminal QR sign-in (wx / qq / mobile)
qmss playlists                              # List created playlists & tracked baselines
qmss compare dir:53                         # Compare all 6 modes side-by-side
qmss proof dir:53 --mode smooth_flow        # Print non-circular empirical sort proof
# Both `sort` and `undo` default to read-only preview (there is no `--dry-run` flag).
# Use `dir:<dirid>` to disambiguate numeric playlist names. A fresh preview replaces the previous confirmation ID.
# Use --no-lyric to skip fetching and sending even cached lyric excerpts.
qmss sort dir:53 --mode smooth_flow         # Preview only (--lock 14:1, --loop/--no-loop)
qmss sort dir:53 --mode incremental_insert --base-order current  # Keep current cloud old-track order by default (or `history`)
qmss sort dir:53 --mode smooth_flow --apply --operation <operation_id>  # Confirm the displayed order
qmss diff                                   # Timestamp-fingerprint patrol for new/removed songs
qmss cache --backfill-versions              # Incrementally backfill fine-grained version tags
qmss cache --backfill-embeddings            # Backfill missing 768-dim embeddings without re-running LLM
qmss snapshots                              # List snapshots (legacy unowned v1 snapshots are shown read-only)
qmss undo <snapshot_id>                     # Preview diff first (deleted songs cannot be recovered); pass --allow-diff on both steps if needed
qmss undo <snapshot_id> --apply --operation <operation_id>
qmss recover 53                             # Read-only verification of an interrupted operation without resending
qmss recover 53 --dismiss --operation <operation_id> --token <token>  # Explicitly lift pause after inspecting a verified conflict (never auto-retries)

# Build standalone Windows (.zip) or macOS (.dmg) locally with live smoke test:
pip install -e ".[all,packaging]"
python scripts/build_release_bundle.py --smoke-test
```
</details>

---

## Compliance, Security Redlines & Acknowledgements

1. **License (GPL-3.0)**: Built on [`L-1124/QQMusicApi`](https://github.com/L-1124/QQMusicApi) (GPL-3.0); this repository is licensed under **GPL-3.0**.
2. **Strict Capability Boundary**: Strictly limited to personal playlist metadata analysis, deterministic ordering, and order sync — **never** includes audio downloading, VIP bypassing, or audio stream extraction.
3. **Automated Privacy Guard**: `.env`, `data/`, `snapshots/`, and local notes are strictly gitignored and audited on every CI run via [`scripts/audit_privacy.py`](scripts/audit_privacy.py).
4. **Acknowledgements**: Big thanks to [`L-1124/QQMusicApi`](https://github.com/L-1124/QQMusicApi) for maintaining the QQ Music protocol wrapper. See [CONTRIBUTING.md](CONTRIBUTING.md) to get involved!
