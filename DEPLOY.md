# デプロイ手順書 — クラウド化（GitHub Actions + Supabase + Streamlit Cloud）

短売り比率インテリジェンスを **PC非依存で定時取得 ＋ スマホからWeb閲覧** にするための手順。
コード側（フェーズ1〜5）は実装済み。本書はアカウント操作が必要なフェーズ4のチェックリスト。

構成:

```
GitHub Actions (平日19:00 JST)         Streamlit Community Cloud (常時)
   └─ scripts/fetch_short_ratio.py        └─ app/streamlit_app.py
        取得→テーマ→AIレポート                 Supabaseを読んでスマホ表示
        │                                      │
        └──────────► Supabase (PostgreSQL) ◄───┘
```

DB接続は環境変数 `DATABASE_URL` で決まる。設定あり=Supabase、なし=ローカルSQLite（開発用）。

---

## ステップ1: Supabase プロジェクト作成 & 接続文字列取得

1. https://supabase.com でプロジェクトを新規作成（リージョンは Tokyo 推奨）
2. 作成時の **Database Password** を控える
3. Project Settings → **Database** → Connection string → **Session pooler** タブの URI をコピー
   - 形式: `postgresql://postgres.xxxxxxxx:[YOUR-PASSWORD]@aws-0-ap-northeast-1.pooler.supabase.com:5432/postgres`
   - `[YOUR-PASSWORD]` を実際のパスワードに置換する
   - ※ REST API キー（`sb_secret_` / anon key）は今回**使わない**。SQLAlchemyはこのPostgres URIで直接つなぐ

テーブルは初回接続時に `Base.metadata.create_all()` が自動生成するので、手動SQLは不要。

---

## ステップ2: 既存データの移行（ローカル SQLite → Supabase）

手元の PowerShell で:

```powershell
$env:DATABASE_URL = "postgresql://postgres.xxxx:[PASSWORD]@aws-0-ap-northeast-1.pooler.supabase.com:5432/postgres"
python -m scripts.migrate_sqlite_to_supabase --dry-run   # 件数だけ確認
python -m scripts.migrate_sqlite_to_supabase             # 本実行
```

`--dry-run` で移行元の件数が表示される。本実行後 "移行完了: 合計 N 件" が出ればOK。
（宛先に既にデータがあるテーブルはスキップされる。やり直す場合は Supabase 側で該当テーブルを空にする）

---

## ステップ3: GitHub に Public リポジトリを作成して push

Streamlit Cloud Free は **Public リポジトリ必須**。`.env` / `*.db` / `data/` / `.streamlit/secrets.toml` は
`.gitignore` 済みなので、APIキー・DB・個人データは公開されない。

```powershell
gh repo create short-ratio-intel --public --source=. --remote=origin --push
# 既にリモートがある場合: git push -u origin main
```

---

## ステップ4: GitHub Secrets を登録

各シークレットは **1行ずつ単独実行**して対話モードで貼り付ける（複数行スクリプトで一気に貼らない）。

```powershell
gh secret set DATABASE_URL -R <OWNER>/short-ratio-intel
gh secret set GEMINI_API_KEY -R <OWNER>/short-ratio-intel
gh secret set TAVILY_API_KEY -R <OWNER>/short-ratio-intel
# 任意
gh secret set SLACK_WEBHOOK_URL -R <OWNER>/short-ratio-intel
gh secret set JQUANTS_EMAIL -R <OWNER>/short-ratio-intel
gh secret set JQUANTS_PASSWORD -R <OWNER>/short-ratio-intel
```

`? Paste your secret:` のプロンプトが出たら右クリック貼り付け → Enter（マスク表示される）。

---

## ステップ5: ワークフローの動作確認（手動実行）

GitHub の **Actions タブ → 「空売り比率 定時取得・AIレポート生成」→ Run workflow** から手動実行。
モードは `full` / `fetch-only` / `no-news` を選べる。

> ⚠️ **`gh workflow run` をループやリトライで叩かないこと。** 一時的な500エラーでも、報告してから単発で1回だけ。
> （過去にリトライループでワークフロー60連続実行・メール100通の事故あり）

---

## ステップ6: Streamlit Community Cloud にデプロイ

1. https://share.streamlit.io → New app → 当該 Public リポジトリ / `main` / `app/streamlit_app.py` を指定
2. **Advanced settings → Secrets** に `.streamlit/secrets.toml.example` の内容を貼る（値は本物に置換）
3. `[auth]` はステップ7で Cloudflare に登録した値を入れる（1項目でも欠けるとアプリは開かない）
4. Deploy → 発行された `https://xxxx.streamlit.app` をスマホでブックマーク

### Secrets 変更後のトラブル時
- Manage app → **Reboot app** → ブラウザ **Ctrl+F5**（ハードリロード）→ 再ログイン
- 「ログイン設定が足りないか正しくない」と出たら、表示された項目名を `[auth]` で確認する

---

## ステップ7: ログイン（Cloudflare Access の本人確認）

Streamlit Cloud のアプリは Cloudflare の後ろに置けないため、Streamlit の `st.login` から Cloudflare を呼び出す。
Streamlit の `share` 設定は public のままにする。

1. Cloudflare → **Zero Trust** → **Access controls** → **Applications** → **Create new application** → **SaaS application**
2. Application に名前を入力し、**OIDC** を選んで **Add application**
3. Scopes は `openid`・`email`・`profile`、Redirect URLs は次の2つを登録する
   - `https://<アプリ名>.streamlit.app/oauth2callback`（Secrets の `redirect_uri` にはまずこちらを書く）
   - `https://<アプリ名>.streamlit.app/~/+/oauth2callback`（予備）
4. Access policies は既存の **OWNER ONLY** を付ける。セッションの長さを選べる場合は24時間以下にする
   （長いと、30日後の再ログインが確認コードなしで通る）
5. 表示された Client ID・Client secret・Configuration endpoint を、Streamlit Cloud の Secrets の `[auth]` に貼る
   （Client secret は作成時の1回しか表示されない）

### ID・パスワード方式からの切り替えと、元に戻すとき

切り替え前のコードは、`[auth]` が無いと**誰にでも開く**。切り替えの前後も、戻すときも、`[auth]` を空にしない。

1. 先に Secrets の `[auth]` へ新しい6項目を**書き足す**。元の `username`・`password_hash` は残す（前のコードはそのまま動く）
2. 新しいコードを main へ反映し、Reboot してログインを確かめる
3. 戻すときは main の変更を取り消して Reboot する。元の2項目が残っているので、ID・パスワードで入れる
4. 安定したら元の2項目を消す。それ以後に戻すときは、先に2項目を書き戻す

`[auth.default]` のような下の階層は作らない（Streamlit がそちらを優先するため、あると開かない）。

- **ログイン状態は最長30日**（Streamlit の固定仕様。使い続けても延長されず、短くも長くもできない）
- 本人確認の後に元の画面へ戻れずエラーになるときは、Secrets の `redirect_uri` を予備のURLに変えて Reboot する
  （Community Cloud で報告のある不具合への備え。公式の説明は無い）
- Streamlit の無料枠で非公開にできるアプリは1本だけで、`[auth]` を使うアプリもその1本に数えると公式に書かれている。
  ほかに非公開アプリがあるときは、設定を入れる前に枠を確認する
- 端末を紛失したら `cookie_secret` を新しい値に変えて Reboot する。全端末がログアウトになる。
  Cloudflare 側でセッションを切っても、発行済みの30日間のログインは切れない

---

## メモ

- Streamlit Cloud は secrets.toml の**トップレベル文字列キー**を `os.environ` にも反映するため、
  `config/settings.py` の `os.getenv()` がそのまま読む。`[auth]` セクションは `st.secrets` 経由（ログイン処理と Streamlit 本体が参照）。
- スケジュールは `.github/workflows/daily_fetch.yml` の cron `0 10 * * 1-5`（=平日19:00 JST）。変更時はUTCで書く。
- ローカル開発は従来どおり `DATABASE_URL` 未設定で SQLite を使えば影響なし。
