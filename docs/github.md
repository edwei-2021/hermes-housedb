# GitHub repository：建立、安裝、更新

這份說明怎麼把 housedb 放上 GitHub、在其他電腦安裝，以及之後怎麼更新和保留 agent 對 skill 的修改。

- [0. 開始前先決定](#0-開始前先決定)
- [1. 前置準備](#1-前置準備)
- [2. 建立 repository](#2-建立-repository)
- [3. 確認上傳結果](#3-確認上傳結果)
- [4. 建議的 repository 設定](#4-建議的-repository-設定)
- [5. 在其他電腦安裝](#5-在其他電腦安裝)
- [6. 日常修改與更新](#6-日常修改與更新)
- [7. 把 agent 對 skill 的修改帶回 repo](#7-把-agent-對-skill-的修改帶回-repo)
- [8. 發布版本](#8-發布版本)
- [個人設定不在 repo 裡](#個人設定不在-repo-裡)
- [9. 改成公開 repository 前的檢查](#9-改成公開-repository-前的檢查)

---

## 0. 開始前先決定

| 項目 | 建議 |
|---|---|
| 公開或私人 | **先用私人（Private）**。`examples/fixtures/` 有兩筆依真實物件頁重建的資料；改成公開前請先看第 9 節 |
| repository 名稱 | 例如 `hermes-housedb`。下文以 `你的帳號/hermes-housedb` 表示 |
| 授權 | 已附 MIT 授權，著作權人寫的是「housedb contributors」，可以改成你的名字（`LICENSE` 第 3 行） |

## 1. 前置準備

```bash
git --version                                   # 需要 git
git config --global user.name  "你的名字"
git config --global user.email "你的 GitHub email"
```

建議另外安裝 GitHub CLI（`gh`），建立 repo 和發布版本都比較方便；Hermes 從私人 repo 安裝 skill 時也會用它取得權限：

```bash
# macOS：brew install gh；Ubuntu：sudo apt install gh；Windows：winget install GitHub.cli
gh auth login                                   # 依提示登入，選 HTTPS
```

## 2. 建立 repository

先解壓縮並建立本機 git repository：

```bash
unzip hermes-housedb.zip
cd hermes-housedb
git init -b main
git add .
git status                                      # 確認清單裡沒有 *.db、snapshots/
git commit -m "housedb 1.0.0：Hermes skills 與原型"
```

### 方法 A：用 gh（一行完成）

```bash
gh repo create hermes-housedb --private --source . --remote origin --push \
  --description "Hermes Agent skills：台灣房屋刊登擷取、跨平台去重、搜尋與定時擷取"
```

### 方法 B：用 GitHub 網頁

1. 打開 <https://github.com/new>
2. Repository name 填 `hermes-housedb`，選 **Private**
3. **不要**勾選「Add a README」「Add .gitignore」「Choose a license」（這些檔案 repo 裡已經有，勾了會在第一次 push 時衝突）
4. 按 Create repository，然後在本機執行：

```bash
git remote add origin https://github.com/你的帳號/hermes-housedb.git
git push -u origin main
```

用 HTTPS push 時，密碼欄要填 Personal Access Token（GitHub 設定 → Developer settings → Personal access tokens），不是登入密碼。已經用 `gh auth login` 登入的話，git 會自動使用 gh 的權限。

## 3. 確認上傳結果

1. **CI**：repo 頁面的 Actions 頁籤，`ci` 工作出現綠色勾勾。第一次約 3–5 分鐘（要安裝 Chromium）。
   CI 會執行：SKILL.md 格式檢查、shell 語法檢查、全部測試（含 Chromium 整合測試）、1 萬筆效能抽查。
2. **沒有上傳資料檔**：

   ```bash
   git ls-files | grep -E '\.db$|snapshots/|exports/' || echo "沒有資料檔"
   ```

3. 首頁顯示 `README.md`。

CI 失敗時，點進失敗的步驟看錯誤訊息；在本機跑同樣的指令重現：

```bash
python3 tools/validate_skills.py skills/real-estate
python3 -m pytest -q skills/real-estate/listing-db-pipeline/scripts/tests
```

## 4. 建議的 repository 設定

都是選用的：

| 設定 | 位置 | 作用 |
|---|---|---|
| 分支保護 | Settings → Branches → Add rule → `main`，勾「Require status checks to pass」，選 `test` | 測試沒過不能合併進 main |
| Topics | 首頁右側 About 的齒輪 | 例如 `hermes-agent`、`agent-skills`、`real-estate`、`taiwan` |
| Dependabot | Settings → Code security → Dependabot version updates | 自動提醒 Playwright 與 GitHub Actions 的更新 |

## 5. 在其他電腦安裝

三種方式的差異見 `docs/user-guide.md` 的「安裝」一節。

### 方式 A：clone ＋ install.sh（建議）

```bash
git clone https://github.com/你的帳號/hermes-housedb.git ~/repos/hermes-housedb
cd ~/repos/hermes-housedb
bash install.sh
```

私人 repo 需要先 `gh auth login`，或用 SSH 網址（`git@github.com:你的帳號/hermes-housedb.git`）。

### 方式 B：clone ＋ external_dirs

```bash
git clone https://github.com/你的帳號/hermes-housedb.git ~/repos/hermes-housedb
cd ~/repos/hermes-housedb
bash install.sh --external
```

再依畫面提示，在 `~/.hermes/config.yaml` 的 `skills.external_dirs` 加入 `~/repos/hermes-housedb/skills`。

### 方式 C：Hermes Skills Hub（不 clone）

```bash
for s in listing-db-pipeline listing-search listing-ai-extract listing-parser-authoring listing-dedup-review listing-crawl-scheduler; do
  hermes skills install 你的帳號/hermes-housedb/skills/real-estate/$s --category real-estate
done
```

- **`--category real-estate` 不能省略**，所有 skill 要在同一個分類目錄下才能互相引用程式。
- 私人 repo：Hermes 依序使用環境變數 `GITHUB_TOKEN`／`GH_TOKEN`，或 `gh auth token` 的權限。
- 從自己的 repo 安裝屬於 community 信任等級，會經過安全掃描；有非危險等級的發現時需要加 `--force`。
- 這個方式不會執行 `install.sh`，Python 套件、排程腳本與 `~/housedb/AGENTS.md` 要另外處理（步驟見 `docs/user-guide.md` 方法 C）。

如果想用 `hermes skills tap add 你的帳號/hermes-housedb` 把整個 repo 加成來源：Hermes 預設只在 `skills/` 下一層找 skill，
這個 repo 的 skill 在 `skills/real-estate/` 下，所以要改 `~/.hermes/skills/.hub/taps.json`，把路徑設成 `skills/real-estate/`：

```json
{"taps": [{"repo": "你的帳號/hermes-housedb", "path": "skills/real-estate/"}]}
```

## 6. 日常修改與更新

在 repo 裡修改（可以請 Hermes 在 repo 目錄裡做，它會讀根目錄的 `AGENTS.md` 開發規則）：

```bash
git switch -c fix/591-labels                    # 開一個分支（選用）
# ……修改……
python3 tools/validate_skills.py skills/real-estate
python3 -m pytest -q skills/real-estate/listing-db-pipeline/scripts/tests
# 改變 skill 行為時：提高該 SKILL.md 的 version，並在 CHANGELOG.md 記一筆
git add -A
git commit -m "591：補上新的總價標籤"
git push -u origin fix/591-labels
gh pr create --fill                             # 開 pull request；CI 通過後合併
```

其他電腦更新：

| 安裝方式 | 更新指令 |
|---|---|
| A | 先 `bash tools/pull-installed-skills.sh --check`（見第 7 節），再 `git pull && bash install.sh` |
| B | `git pull`（skills 直接生效；有改 requirements.txt 時再跑一次 `bash install.sh --external`） |
| C | `hermes skills check` 看有沒有更新，`hermes skills update` 更新（本機修改過的會被略過，除非加 `--force`） |

## 7. 把 agent 對 skill 的修改帶回 repo

Hermes 會在使用中更新 skill，例如在 Pitfalls 補上某個平台改版的經驗。這些修改寫在**已安裝的那一份**：

| 安裝方式 | 修改發生在 | 帶回 repo 的方法 |
|---|---|---|
| A | `~/.hermes/skills/real-estate/` | `tools/pull-installed-skills.sh` |
| B | repo 本身 | 直接 `git diff` 檢查後提交 |
| C | `~/.hermes/skills/real-estate/` | 同 A |

方式 A 的流程：

```bash
cd ~/repos/hermes-housedb
git pull                                        # 先同步遠端
bash tools/pull-installed-skills.sh --check     # 只列出差異
bash tools/pull-installed-skills.sh             # 複製回 repo
git diff                                        # 逐一檢查
git checkout -- 不要的檔案                       # 還原不要的修改
python3 tools/validate_skills.py skills/real-estate
python3 -m pytest -q skills/real-estate/listing-db-pipeline/scripts/tests
git commit -am "帶回 agent 在使用中補充的 Pitfalls"
git push
bash install.sh                                 # 讓已安裝版本和 repo 一致
```

**順序很重要**：要先帶回再執行 `install.sh`。`install.sh` 會覆蓋已安裝的 skill；雖然舊版本會備份到 `~/.hermes/skill-backups/`，安裝腳本也會提醒哪些 skill 有本機修改，但從備份手動合併比較麻煩。

檢查 agent 的修改時注意：

- description 是否變長超過 60 字元（`validate_skills.py` 會警告）
- Pitfalls 是否寫成具體規則，而不是單次事件的流水帳
- 有沒有把真實物件資料或個資寫進 skill

## 8. 發布版本

```bash
git tag -a v1.0.0 -m "housedb 1.0.0"
git push origin v1.0.0
gh release create v1.0.0 --title "housedb 1.0.0" --notes-file CHANGELOG.md
```

安裝指定版本：

```bash
git clone --branch v1.0.0 https://github.com/你的帳號/hermes-housedb.git
```

版本號規則建議：修正錯誤 → 第三碼（1.0.1）；新增功能且相容 → 第二碼（1.1.0）；資料表或指令不相容的變動 → 第一碼（2.0.0）。

## 個人設定不在 repo 裡

`~/housedb/TASK.md`（你的任務說明）、`~/housedb/houses.db`（資料）都在工作目錄，不在 repo 裡；repo 只有 `workspace/TASK.md` 範本。
想備份或在多台電腦共用任務說明，可以另外建一個私人 repo，或手動複製。不要把它提交到公開的 repo，裡面有你關注的地區和預算。

## 9. 改成公開 repository 前的檢查

1. **範例資料**：`examples/fixtures/591_20810925.json`、`sinyi_6128CP.json` 是依真實物件頁重建的（價格、坪數、地址到路段、仲介公司名稱）。公開前可以考慮改成合成資料；改了之後要同步更新 `walkthrough.md` 與相關測試。
2. **個資**：

   ```bash
   grep -rnE '09[0-9]{2}-?[0-9]{3}-?[0-9]{3}|0[2-8]-?[0-9]{7,8}' skills/ docs/ || echo "沒有找到電話號碼"
   ```

3. **歷史紀錄**：`git log --all --stat | grep -E '\.db$|snapshots/'` 應該沒有輸出。資料檔一旦提交過，就算之後刪除也還在歷史裡。
4. **網站條款**：README 已說明使用者要遵守各網站的 robots.txt 與服務條款；公開後別人也會用這套程式，可以考慮在 README 再強調一次。
5. 在 Settings → General → Danger Zone → Change visibility 改成 Public。
