"""Local web app: upload a P&ID, run the extraction, review the rows, export to Excel.

Listens on 127.0.0.1 only. The API key stays on the server: the browser is told only whether one is
set. Extraction runs as a child process, because PDFium must not be used from two threads at once,
and so that it can be stopped."""
from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import getproxies

from dotenv import dotenv_values
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import chat, export, pipeline, render
from .config import SHELL_ENV, Settings
from .geometry import expand
from .llm import total_ledger_usd
from .review import Review, ReviewError

ROOT = Path(__file__).resolve().parent.parent
STATIC = Path(__file__).parent / "static"
MAX_UPLOAD = 100 * 1024 * 1024
TILE = 512
ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}")
_pdf_lock = threading.Lock()


# ---------- settings ----------
def setting(name: str) -> str | None:
    """Same order as the extractor (shell first, then .env), but read fresh, so that filling in .env
    needs no restart."""
    return SHELL_ENV.get(name) or dotenv_values(ROOT / ".env").get(name) or None


def _real(value: str | None) -> bool:
    return bool(value) and "your-key" not in value and "your-gateway" not in value


def connection() -> dict:
    key = setting("PID_API_KEY") or setting("ANTHROPIC_API_KEY") or setting("ANTHROPIC_AUTH_TOKEN")
    url = setting("ANTHROPIC_BASE_URL")
    problem = None
    if not _real(key):
        problem = "No API key yet. Put it in PID_API_KEY in the .env file, then try again."
    elif url and not _real(url):
        problem = "ANTHROPIC_BASE_URL in the .env file is still the example address."
    return {"ready": problem is None, "problem": problem,
            "host": (urlsplit(url).hostname if _real(url) else "not set" if url else "api.anthropic.com") or "unknown",
            "model": setting("PID_MODEL") or "claude-sonnet-5-5",
            "max_run_usd": float(setting("PID_MAX_RUN_USD") or 3),
            "max_chat_usd": float(setting("PID_MAX_CHAT_USD") or 0.5)}


def model_client():
    import anthropic
    return anthropic.Anthropic(api_key=setting("PID_API_KEY") or setting("ANTHROPIC_API_KEY") or setting("ANTHROPIC_AUTH_TOKEN"),
                               base_url=setting("ANTHROPIC_BASE_URL") or "https://api.anthropic.com",
                               max_retries=2, timeout=120)


def unreachable() -> str | None:
    """Try to open a connection (nothing is sent), so a wrong address shows at once and not after
    many slow retries."""
    if getproxies():  # behind a proxy a direct connection proves nothing
        return None
    url = urlsplit(setting("ANTHROPIC_BASE_URL") or "https://api.anthropic.com")
    try:
        socket.create_connection((url.hostname, url.port or (80 if url.scheme == "http" else 443)), timeout=8).close()
    except (OSError, ValueError, TypeError) as e:
        return f"Could not reach the gateway at {url.hostname}. Check ANTHROPIC_BASE_URL in .env and your connection. (Details: {e})"
    return None


# ---------- extraction job ----------
class Job:
    """One extraction, in a child process, followed through the lines it prints."""

    def __init__(self, run_id: str, name: str, cmd: list[str], demo: bool):
        self.info = {"run_id": run_id, "name": name, "demo": demo, "state": "running", "phase": "Rendering the drawing",
                     "tiles_done": 0, "tiles_total": 0, "spent": 0.0, "tile_errors": [], "error": None}
        env = {**SHELL_ENV, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
        self.proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     text=True, encoding="utf-8", errors="replace")
        threading.Thread(target=self._follow, daemon=True).start()

    def _follow(self) -> None:
        i, last, ok = self.info, "", 0
        for line in self.proc.stdout:
            line = line.strip()
            last = line or last
            if m := re.search(r"spent \$([\d.]+\d)", line):
                i["spent"] = float(m[1])
            if m := re.match(r"page (\d+): (\d+) tiles", line):
                i["tiles_total"] += int(m[2])
                i["phase"] = f"Reading page {m[1]}"
            elif m := re.match(r"(p\d+_r\d+_c\d+): (.*?)\s*\(spent \$", line):
                i["tiles_done"] += 1
                if re.match(r"\d+ items", m[2]):
                    ok += 1
                else:
                    i["tile_errors"].append(f"{m[1]}: {m[2]}")
                    if not ok and len(i["tile_errors"]) >= 4:  # nothing gets through: stop trying
                        self.stop("failed", _explain(m[2]))
            elif line.startswith("close-up pass:"):
                i["phase"] = "Re-reading unclear symbols"
            elif line.startswith("done in"):
                i["phase"] = "Finishing"
        code = self.proc.wait()
        if i["state"] == "running":
            if code == 0:
                i["state"] = "done"
            else:
                i["error"] = _explain(i["tile_errors"][0] if i["tile_errors"] else last)
                i["state"] = "failed"

    def stop(self, state: str, error: str | None = None) -> None:
        if self.info["state"] == "running":
            self.info.update(state=state, error=error)
            self.proc.terminate()


def _explain(detail: str) -> str:
    detail = re.sub(r"\s+", " ", detail)[:300]
    for pattern, text in (
        (r"Authentication|401|PermissionDenied|403", "The gateway refused the key. Check PID_API_KEY in .env."),
        (r"APIConnection|Connection error|Timeout|getaddrinfo",
         "Could not reach the gateway. Check ANTHROPIC_BASE_URL in .env and your connection."),
        (r"budget|credit|402|RateLimit|429", "The gateway would not take more requests: the budget may be used up."),
        (r"Run spend reached", "The spend limit for one run was reached. Raise PID_MAX_RUN_USD in .env to go further."),
    ):
        if re.search(pattern, detail, re.I):
            return f"{text} (Details: {detail})"
    return detail or "The extraction stopped without saying why."


# ---------- request bodies ----------
class StartRun(BaseModel):
    upload_id: str
    demo: bool = False


class RowEntry(BaseModel):
    status: str
    edits: dict[str, str | None] = {}
    note: str | None = None


class NewRow(BaseModel):
    list: str
    page: int
    box: list[float] = Field(min_length=4, max_length=4)


class NewFinding(BaseModel):
    severity: str
    message: str
    rows: list[str] = Field(max_length=50)


class Question(BaseModel):
    text: str = Field("", max_length=2000)
    page: int = 0
    check: bool = False


def create_app(runs_dir: Path | None = None) -> FastAPI:
    runs = (runs_dir or ROOT / "runs").resolve()
    uploads = runs / "_uploads"
    app = FastAPI(title="P&ID lists", docs_url=None, redoc_url=None, openapi_url=None)
    state: dict[str, Job | None] = {"job": None}
    start_lock = threading.Lock()
    asking: set[str] = set()
    sheets: OrderedDict[tuple[str, int], list[Image.Image]] = OrderedDict()

    # Another web page open in the same browser must not be able to drive this server (and spend money):
    # reject foreign Host headers, and require a header that cross-site pages cannot send.
    @app.middleware("http")
    async def same_app_only(request: Request, call_next):
        if request.method not in ("GET", "HEAD") and request.headers.get("x-pid-app") != "1":
            return JSONResponse({"detail": "Requests must come from the app."}, 403)
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = \
            "default-src 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers.setdefault("Cache-Control", "no-cache")
        return response

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.exception_handler(ReviewError)
    async def review_error(_, exc):
        return JSONResponse({"detail": str(exc)}, 400)

    def run_dir(run_id: str) -> Path:
        d = runs / run_id
        if not ID_RE.fullmatch(run_id) or not (d / "run.json").is_file():
            raise HTTPException(404, "No such run.")
        return d

    # ----- home -----
    @app.get("/api/status")
    def status():
        job = state["job"]
        return {**connection(), "spent_total": round(total_ledger_usd(ROOT / Settings().ledger_path), 2),
                "job": job.info if job else None}

    @app.post("/api/uploads")
    async def upload(request: Request, name: str = "drawing.pdf"):
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > MAX_UPLOAD:
                raise HTTPException(413, f"The file is larger than {MAX_UPLOAD // 1024 // 1024} MB.")
        if b"%PDF-" not in data[:1024]:
            raise HTTPException(400, "That file is not a PDF.")
        stem = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(name.replace("\\", "/")).stem).strip("_-")[:60] or "drawing"
        upload_id = f"{stem}-{hashlib.sha256(data).hexdigest()[:10]}"
        folder = uploads / upload_id
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{stem}.pdf"
        path.write_bytes(data)
        from starlette.concurrency import run_in_threadpool

        def work():
            s = Settings()
            s.model = connection()["model"]
            with _pdf_lock:
                return pipeline.estimate(str(path), s)
        try:
            est = await run_in_threadpool(work)
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise HTTPException(400, "This PDF could not be opened. It may be damaged or password-protected.")
        return {"upload_id": upload_id, "name": path.name, "size": len(data), **est}

    @app.post("/api/runs")
    def start(body: StartRun):
        folder = uploads / body.upload_id
        if not ID_RE.fullmatch(body.upload_id) or not folder.is_dir():
            raise HTTPException(404, "Upload the drawing again.")
        pdf = next(folder.glob("*.pdf"))
        with start_lock:
            if state["job"] and state["job"].info["state"] == "running":
                raise HTTPException(409, "An extraction is already running.")
            if not body.demo and (problem := connection()["problem"] or unreachable()):
                raise HTTPException(400, problem)
            run_id = f"{pdf.stem}-{datetime.now():%Y%m%d-%H%M%S}"
            cmd = [sys.executable, "-m", "pid_extract", "demo" if body.demo else "run", str(pdf), "--out", str(runs / run_id)]
            state["job"] = Job(run_id, pdf.name, cmd, body.demo)
        return state["job"].info

    @app.get("/api/job")
    def job():
        return state["job"].info if state["job"] else None

    @app.post("/api/job/cancel")
    def cancel():
        if state["job"]:
            state["job"].stop("cancelled")
        return job()

    @app.get("/api/runs")
    def list_runs():
        out = []
        for d in runs.iterdir() if runs.is_dir() else []:
            if not (d / "run.json").is_file() or not ID_RE.fullmatch(d.name):
                continue
            try:
                m = Review(d).merged()
            except (ValueError, KeyError):
                continue
            rows = [r for v in m["lists"].values() for r in v]
            out.append({"run_id": d.name, "source": m["meta"]["source"], "created": m["meta"]["created"],
                        "demo": bool(m["meta"].get("demo")), "rows": len(rows),
                        "reviewed": sum(r["status"] != "pending" for r in rows),
                        "spent": m["meta"]["spend"]["usd"], "modified": (d / "run.json").stat().st_mtime})
        return sorted(out, key=lambda r: -r["modified"])

    # ----- review -----
    def view(run_id: str) -> dict:
        d = run_dir(run_id)
        m = Review(d).merged()
        pages = []
        for p in m["pages"]:
            w, h = p["width_pt"], p["height_pt"]
            scale = _view_scale(w, h) if (d / "source.pdf").exists() else p["image_dpi"] / 72
            pages.append({"page": p["page"], "width_pt": w, "height_pt": h, "scale": scale, "tile": TILE,
                          "vector": p["vector"]})
        return {"run_id": run_id, "meta": m["meta"], "pages": pages, "lists": m["lists"], "findings": m["findings"],
                "columns": export.COLUMNS, "titles": export.TITLES}

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str):
        return view(run_id)

    @app.put("/api/runs/{run_id}/rows/{row_id}")
    def put_row(run_id: str, row_id: str, body: RowEntry):
        Review(run_dir(run_id)).set_row(row_id, body.status, body.edits, body.note)
        return view(run_id)

    @app.post("/api/runs/{run_id}/rows")
    def add_row(run_id: str, body: NewRow):
        row_id = Review(run_dir(run_id)).add_row(body.list, body.page, body.box)
        return {"row_id": row_id, "run": view(run_id)}

    @app.delete("/api/runs/{run_id}/rows/{row_id}")
    def delete_row(run_id: str, row_id: str):
        Review(run_dir(run_id)).remove_added(row_id)
        return view(run_id)

    @app.post("/api/runs/{run_id}/findings")
    def add_finding(run_id: str, body: NewFinding):
        Review(run_dir(run_id)).add_finding(body.severity, body.message, body.rows)
        return view(run_id)

    @app.delete("/api/runs/{run_id}/findings/{finding_id}")
    def delete_finding(run_id: str, finding_id: str):
        Review(run_dir(run_id)).remove_finding(finding_id)
        return view(run_id)

    @app.get("/api/runs/{run_id}/export.xlsx")
    def export_xlsx(run_id: str):
        m = Review(run_dir(run_id)).merged()
        buf = io.BytesIO()
        export.to_excel(m, buf)
        name = f"{Path(m['meta']['source']).stem}{' DEMO' if m['meta'].get('demo') else ''} lists.xlsx"
        return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{re.sub(r"[^A-Za-z0-9 ._-]", "_", name)}"'})

    # ----- drawing -----
    def levels(run_id: str, page: int) -> list[Image.Image]:
        """The sheet at full size and halved again and again; level 0 is the sharpest."""
        d = run_dir(run_id)
        with _pdf_lock:
            if (run_id, page) in sheets:
                sheets.move_to_end((run_id, page))
                return sheets[run_id, page]
            info = next((p for p in Review(d).run()["pages"] if p["page"] == page), None)
            if info is None:
                raise HTTPException(404, "No such page.")
            if (d / "source.pdf").exists():
                doc = render.open_pdf(str(d / "source.pdf"))
                img = render.render_page(doc, page, _view_scale(info["width_pt"], info["height_pt"]) * 72)
                doc.close()
            else:
                img = Image.open(d / info["image"]).convert("L")
            out = [img]
            while max(out[-1].size) > TILE:
                # darken a little at each step, or thin pipe lines fade away when zoomed out
                out.append(out[-1].reduce(2).point([round(255 * (v / 255) ** 1.35) for v in range(256)]))
            sheets[run_id, page] = out
            while len(sheets) > 2:
                sheets.popitem(last=False)
            return out

    def png(img: Image.Image) -> Response:
        buf = io.BytesIO()
        img.save(buf, "PNG", compress_level=3)
        return Response(buf.getvalue(), media_type="image/png", headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/api/runs/{run_id}/pages/{page}/tiles/{level}/{x}/{y}")
    def tile(run_id: str, page: int, level: int, x: int, y: int):
        ls = levels(run_id, page)
        if not 0 <= level < len(ls) or x < 0 or y < 0 or x * TILE >= ls[level].width or y * TILE >= ls[level].height:
            raise HTTPException(404, "No such tile.")
        img = ls[level]
        return png(img.crop((x * TILE, y * TILE, min((x + 1) * TILE, img.width), min((y + 1) * TILE, img.height))))

    @app.get("/api/runs/{run_id}/pages/{page}/crop")
    def crop(run_id: str, page: int, x0: float, y0: float, x1: float, y1: float):
        img = levels(run_id, page)[0]
        info = next(p for p in Review(run_dir(run_id)).run()["pages"] if p["page"] == page)
        k = img.width / info["width_pt"]
        # room around the symbol, so its connections and neighbours are visible too
        side = max(x1 - x0, y1 - y0, 12) * 1.7
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        half = (max(side, (x1 - x0) * 1.15) / 2, max(side * 0.75, (y1 - y0) * 1.15) / 2)
        box = [max(0, (cx - half[0]) * k), max(0, (cy - half[1]) * k),
               min(img.width, (cx + half[0]) * k), min(img.height, (cy + half[1]) * k)]
        if not (box[2] - box[0] >= 1 and box[3] - box[1] >= 1):
            raise HTTPException(400, "That spot is outside the page.")
        out = img.crop(tuple(int(v) for v in box))
        out.thumbnail((1000, 1000))
        return png(out)

    # ----- assistant -----
    ledger = ROOT / Settings().ledger_path

    def chat_spent(run_id: str) -> float:  # from the ledger, so clearing the conversation does not reset it
        return total_ledger_usd(ledger, f"chat:{run_id}")

    def chat_view(run_id: str) -> dict:
        d, c = run_dir(run_id), connection()
        demo = bool(Review(d).run()["meta"].get("demo"))
        return {"messages": chat.ChatLog(d).load(), "problem": None if demo else c["problem"], "demo": demo,
                "cap": c["max_chat_usd"], "spent": round(chat_spent(run_id), 4), "busy": run_id in asking}

    @app.get("/api/runs/{run_id}/chat")
    def get_chat(run_id: str):
        return chat_view(run_id)

    @app.post("/api/runs/{run_id}/chat")
    def post_chat(run_id: str, body: Question):
        d, text = run_dir(run_id), "Check this drawing for mistakes" if body.check else body.text.strip()
        if not text:
            raise HTTPException(400, "Type a question first.")
        run, conn = Review(d).merged(), connection()
        demo = bool(run["meta"].get("demo"))
        if not demo and (problem := conn["problem"] or unreachable()):
            raise HTTPException(400, problem)
        left = conn["max_chat_usd"] - chat_spent(run_id)
        if not demo and left <= 0:
            raise HTTPException(400, f"The assistant has used its ${conn['max_chat_usd']:.2f} limit for this drawing. "
                                     "Raise PID_MAX_CHAT_USD in .env to go on.")
        with start_lock:
            if run_id in asking:
                raise HTTPException(409, "Still working on the last question.")
            asking.add(run_id)
        try:
            log = chat.ChatLog(d)
            before = log.load()
            if demo:
                answer = chat.demo_answer(run, body.check)
            else:
                answer = chat.ask(client=model_client(), model=conn["model"], effort=(setting("PID_EFFORT") or "medium").strip(),
                                  cap_usd=left, ledger=ledger, tag=f"chat:{run_id}", run=run,
                                  sheet=lambda p: levels(run_id, p)[0], page=body.page, text=text, history=before,
                                  check=body.check)
            log.save([*before, {"role": "user", "text": text}, {"role": "assistant", **answer}])
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(502, _explain(f"{type(e).__name__}: {e}"))
        finally:
            asking.discard(run_id)
        return chat_view(run_id)

    @app.delete("/api/runs/{run_id}/chat")
    def clear_chat(run_id: str):
        chat.ChatLog(run_dir(run_id)).save([])
        return chat_view(run_id)

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


def _view_scale(w: float, h: float) -> float:
    """Pixels per point for the viewer: 300 dpi, less on very large sheets to limit memory."""
    return min(300 / 72, 12000 / max(w, h))


def serve(port: int = 8000, open_browser: bool = True) -> None:
    import webbrowser

    import uvicorn

    for candidate in range(port, port + 20):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", candidate)) != 0:
                port = candidate
                break
    else:
        raise SystemExit(f"No free port between {port} and {port + 19}.")
    url = f"http://127.0.0.1:{port}"
    print(f"P&ID lists is running at {url}   (Ctrl+C to stop)", flush=True)

    def open_when_ready():
        for _ in range(100):
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    webbrowser.open(url)
                    return
            time.sleep(0.1)

    if open_browser:
        threading.Thread(target=open_when_ready, daemon=True).start()
    uvicorn.run(create_app(), host="127.0.0.1", port=port, log_level="warning")
