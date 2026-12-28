"""呼叫 AI 產文。用環境變數 AI_PROVIDER 切換：

  claude       Claude Code（claude -p），訂閱 token 或 ANTHROPIC_API_KEY
  codex        OpenAI Codex CLI（codex exec）
  antigravity  Google Antigravity CLI（agy -p）
  openai       任何 OpenAI 相容 API：Ollama、LM Studio、vLLM、OpenRouter……

每個 provider 都是 ask(prompt, search) -> 模型回覆的文字。
"""
import json, os, shutil, subprocess, sys, tempfile, urllib.error, urllib.request
from pathlib import Path

last_usage = {}  # 最近一次回報的用量
TIMEOUT = 900


def name():
    return (os.environ.get("AI_PROVIDER") or "claude").strip().lower()


def can_search():
    """時事與技術文章需要上網搜尋；做不到的 provider 就不開放這兩類。"""
    return name() in ("claude", "codex")


def model():
    return os.environ.get("LLM_MODEL", "").strip()


def binary(env_name, command):
    exe = os.environ.get(env_name) or shutil.which(command) or str(Path.home() / ".local/bin" / command)
    if not Path(exe).exists():
        sys.exit(f"找不到 {command}。Docker 請用 AI_CLI 建置參數安裝（見 README），或設定 {env_name}。")
    return exe


def clean_env(*keep):
    """子程序只拿得到自己那家的金鑰。"""
    secret = ("_API_KEY", "_TOKEN", "_PASSWORD")
    return {k: v for k, v in os.environ.items() if k in keep or not k.endswith(secret)}


def run(args, env, prompt=None):
    with tempfile.TemporaryDirectory() as cwd:   # 空資料夾，避免讀到專案檔案
        return subprocess.run(args, input=prompt, capture_output=True, text=True, encoding="utf-8",
                              cwd=cwd, env=env, timeout=TIMEOUT)


def fail(label, detail):
    sys.exit(f"{label} 失敗：{str(detail).strip()[:500]}")


def parse_result(stdout):
    try:
        out = json.loads(stdout)
        if isinstance(out, list):
            out = next(o for o in out if o.get("type") == "result")
        return out
    except (ValueError, StopIteration):
        return {}


def claude(prompt, search):
    token = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")
    if not token and not os.environ.get("ANTHROPIC_API_KEY"):
        sys.exit("找不到 CLAUDE_CODE_OAUTH_TOKEN（執行 ./set-token.sh）或 ANTHROPIC_API_KEY")
    # 兩個都有時 claude -p 會優先用 API 金鑰計費，所以有訂閱 token 就不傳金鑰
    env = clean_env("CLAUDE_CODE_OAUTH_TOKEN" if token else "ANTHROPIC_API_KEY")
    # 只開網路搜尋：沒有讀寫檔案或執行指令的工具
    tools = ["--tools", "WebSearch", "--allowedTools", "WebSearch"] if search else ["--tools", ""]
    r = run([binary("CLAUDE_BIN", "claude"), "-p", "--model", model() or "claude-sonnet-5-6", *tools, "--safe-mode",
             "--strict-mcp-config", "--no-session-persistence", "--output-format", "json"], env, prompt)
    out = parse_result(r.stdout)
    u = out.get("usage") or {}
    last_usage.update(
        input=sum(u.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")),
        output=u.get("output_tokens") or 0,
        searches=(u.get("server_tool_use") or {}).get("web_search_requests") or 0,
        cost_usd=out.get("total_cost_usd") or 0)
    if r.returncode or out.get("is_error"):
        fail("claude -p", out.get("result") or r.stderr or r.stdout)
    return out.get("result") or ""


def codex(prompt, search):
    with tempfile.TemporaryDirectory() as td:
        answer = Path(td) / "answer.txt"
        args = [binary("CODEX_BIN", "codex"), "exec", "-", "--sandbox", "read-only", "--skip-git-repo-check",
                "--ephemeral", "--output-last-message", str(answer)]
        if search:
            args += ["-c", 'web_search="live"']
        if model():
            args += ["--model", model()]
        r = run(args, clean_env("CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "OPENAI_API_KEY"), prompt)
        if r.returncode or not answer.exists():
            fail("codex exec", r.stderr or r.stdout)
        return answer.read_text("utf-8")


def antigravity(prompt, search):
    # 用 API 金鑰時，agy 還需要在設定檔指定 modelProvider
    settings = Path.home() / ".gemini/antigravity-cli/settings.json"
    if os.environ.get("GEMINI_API_KEY") and not settings.exists():
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(json.dumps({"modelProvider": "gemini"}), "utf-8")
    args = [binary("AGY_BIN", "agy"), "-p", prompt, "--output-format", "json", "--sandbox"]
    if model():
        args += ["--model", model()]
    r = run(args, clean_env("GEMINI_API_KEY"))
    out = parse_result(r.stdout)
    u = out.get("usage") or {}
    last_usage.update(input=u.get("input_tokens") or 0, output=u.get("output_tokens") or 0)
    if r.returncode or out.get("status") != "SUCCESS":
        fail("agy", out.get("error") or r.stderr or r.stdout)
    return out.get("response") or ""


def openai(prompt, search):
    base = (os.environ.get("OPENAI_BASE_URL") or "http://host.docker.internal:11434/v1").rstrip("/")
    if not model():
        sys.exit("AI_PROVIDER=openai 需要設定 LLM_MODEL，例如 qwen3:14b")
    headers = {"Content-Type": "application/json"}
    if os.environ.get("OPENAI_API_KEY"):
        headers["Authorization"] = "Bearer " + os.environ["OPENAI_API_KEY"]
    body = json.dumps({"model": model(), "messages": [{"role": "user", "content": prompt}], "stream": False}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(base + "/chat/completions", body, headers), timeout=TIMEOUT) as r:
            out = json.load(r)
        text = out["choices"][0]["message"]["content"]
    except urllib.error.HTTPError as e:
        fail(f"{base}（HTTP {e.code}）", e.read().decode("utf-8", "replace"))
    except (OSError, ValueError, KeyError, IndexError, TypeError) as e:
        fail(base, e)
    u = out.get("usage") or {}
    last_usage.update(input=u.get("prompt_tokens") or 0, output=u.get("completion_tokens") or 0)
    return text


PROVIDERS = {"claude": claude, "codex": codex, "antigravity": antigravity, "openai": openai}


def ask(prompt, search):
    last_usage.clear()
    if name() not in PROVIDERS:
        sys.exit(f"不認得的 AI_PROVIDER：{name()}（可用：{', '.join(PROVIDERS)}）")
    if search and not can_search():
        sys.exit(f"{name()} 不支援上網搜尋，請改產分級故事")
    return PROVIDERS[name()](prompt, search)
