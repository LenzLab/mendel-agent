"""Kernels: one ipykernel per open notebook, shared by the researcher and the agent.

Each KernelSession runs queued cells one at a time, streams outputs into the
NotebookStore as they arrive (which broadcasts them to browsers and autosaves),
and resolves a future with the final outputs, so REST callers can wait.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
import time
import uuid
from pathlib import Path

import nbformat
from jupyter_client.manager import AsyncKernelManager

from .model import NotebookError, NotebookStore

FLUSH_EVERY = 0.1  # seconds between streamed output updates for a running cell


def kernel_transport() -> dict:
    """Unix sockets where available (local only, no open ports); TCP on localhost on Windows.

    Override with MENDEL_KERNEL_TRANSPORT=tcp|ipc.
    """
    transport = os.environ.get("MENDEL_KERNEL_TRANSPORT") or ("tcp" if os.name == "nt" else "ipc")
    if transport == "tcp":
        return {"transport": "tcp", "ip": "127.0.0.1"}
    sock_dir = Path(tempfile.gettempdir()) / f"mendel-{os.getuid()}"
    sock_dir.mkdir(mode=0o700, exist_ok=True)
    return {"transport": "ipc", "ip": str(sock_dir / f"kernel-{uuid.uuid4().hex[:8]}")}


class KernelSession:
    def __init__(self, store: NotebookStore, path: str):
        self.store = store
        self.path = path
        self.km: AsyncKernelManager | None = None
        self.kc = None
        self.queue: asyncio.Queue = asyncio.Queue()
        self.worker: asyncio.Task | None = None
        self.status = "none"
        self.running: str | None = None
        self.queued: list[str] = []
        self._started = asyncio.Event()
        self._start_lock = asyncio.Lock()

    # ---------- lifecycle ----------
    async def ensure_started(self) -> None:
        async with self._start_lock:
            if self.km and await self.km.is_alive():
                return
            await self._set_status("starting")
            self.km = AsyncKernelManager(kernel_name="python3", **kernel_transport())
            # Kernels start in the project root (not the notebook's folder, as Jupyter does), so a
            # path means the same thing to the researcher, the agent and the CLI, and notebooks
            # keep working when moved between folders. Code that must not depend on the cwd can
            # use $MENDEL_PROJECT_ROOT.
            root = str(self.store.root)
            await self.km.start_kernel(cwd=root, env={**os.environ, "MENDEL_PROJECT_ROOT": root})
            self.kc = self.km.client()
            self.kc.start_channels()
            await self.kc.wait_for_ready(timeout=60)
            if not self.worker or self.worker.done():
                self.worker = asyncio.get_running_loop().create_task(self._work())
            await self._set_status("idle")

    async def shutdown(self) -> None:
        await self._cancel_queue("kernel shut down")
        if self.worker:
            self.worker.cancel()
        if self.kc:
            self.kc.stop_channels()
        if self.km:
            try:
                await self.km.shutdown_kernel(now=True)
            except Exception:
                pass
        self.km = self.kc = None
        await self._set_status("none")

    async def interrupt(self) -> None:
        await self._cancel_queue("interrupted")
        if self.km:
            await self.km.interrupt_kernel()

    async def restart(self) -> None:
        await self._cancel_queue("kernel restarted")
        if self.worker:
            self.worker.cancel()
            self.worker = None
        if self.running:
            await self._exec_state(self.running, "idle")
            self.running = None
        if not self.km:
            await self.ensure_started()
            return
        await self._set_status("restarting")
        await self.km.restart_kernel(now=True)
        await self.kc.wait_for_ready(timeout=60)
        self.worker = asyncio.get_running_loop().create_task(self._work())
        await self._set_status("idle")

    # ---------- execution ----------
    async def execute(self, cell_id: str) -> asyncio.Future:
        """Queue a cell. Returns a future that resolves with the run result."""
        fut = asyncio.get_running_loop().create_future()
        note = self.store.get(self.path)
        _, cell = note.find(cell_id)
        if cell["cell_type"] != "code":
            fut.set_result({"cell_id": cell_id, "status": "ok", "outputs": [], "execution_count": None})
            return fut
        await self.ensure_started()
        self.queued.append(cell_id)
        await self.queue.put((cell_id, fut))
        await self._exec_state(cell_id, "queued")
        return fut

    async def _work(self) -> None:
        while True:
            cell_id, fut = await self.queue.get()
            if cell_id in self.queued:
                self.queued.remove(cell_id)
            if fut.done():  # cancelled while waiting
                continue
            try:
                result = await self._run(cell_id)
            except asyncio.CancelledError:
                if not fut.done():
                    fut.set_result({"cell_id": cell_id, "status": "aborted", "outputs": []})
                raise
            except Exception as e:  # never let the worker die
                result = {"cell_id": cell_id, "status": "error", "outputs": [],
                          "error": f"{type(e).__name__}: {e}"}
            if not fut.done():
                fut.set_result(result)
            if result["status"] == "error":
                # Like Jupyter's stop_on_error: abort whatever was queued behind it.
                await self._cancel_queue("a previous cell raised an error")

    async def _run(self, cell_id: str) -> dict:
        try:
            _, cell = self.store.get(self.path).find(cell_id)
        except NotebookError:
            return {"cell_id": cell_id, "status": "aborted", "outputs": [], "error": "cell was deleted"}
        code = cell.get("source", "")
        self.running = cell_id
        await self._exec_state(cell_id, "running")
        await self._set_status("busy")

        outputs: list = []
        count = None
        clear_pending = False
        last_flush = 0.0
        dirty = False

        async def flush(force=False):
            nonlocal last_flush, dirty
            if not dirty or (not force and time.monotonic() - last_flush < FLUSH_EVERY):
                return
            try:
                await self.store.apply(self.path, {"kind": "outputs", "id": cell_id,
                                                   "outputs": outputs, "execution_count": count})
            except NotebookError:
                pass  # cell deleted while running
            last_flush, dirty = time.monotonic(), False

        await self.store.apply(self.path, {"kind": "outputs", "id": cell_id, "outputs": [],
                                           "execution_count": None})
        msg_id = self.kc.execute(code, allow_stdin=False, stop_on_error=True)
        status = "ok"
        try:
            while True:
                try:
                    msg = await self.kc.get_iopub_msg(timeout=FLUSH_EVERY)
                except Exception:  # queue.Empty on timeout
                    await flush()
                    if not await self.km.is_alive():
                        status = "error"
                        outputs.append(nbformat.v4.new_output("error", ename="KernelDied",
                                       evalue="The kernel died while running this cell.", traceback=[]))
                        dirty = True
                        break
                    continue
                if msg["parent_header"].get("msg_id") != msg_id:
                    continue
                mtype, content = msg["msg_type"], msg["content"]
                if mtype == "status" and content.get("execution_state") == "idle":
                    break
                if mtype == "execute_input":
                    count = content.get("execution_count")
                    dirty = True
                elif mtype == "clear_output":
                    if content.get("wait"):
                        clear_pending = True
                    else:
                        outputs.clear()
                        dirty = True
                elif mtype in ("stream", "display_data", "execute_result", "error"):
                    if clear_pending:
                        outputs.clear()
                        clear_pending = False
                    out = nbformat.v4.output_from_msg(msg)
                    if mtype == "execute_result":
                        count = content.get("execution_count", count)
                    if mtype == "error":
                        status = "error"
                    if (mtype == "stream" and outputs and outputs[-1].get("output_type") == "stream"
                            and outputs[-1].get("name") == out["name"]):
                        outputs[-1]["text"] += out["text"]
                    else:
                        outputs.append(out)
                    dirty = True
                await flush()
        finally:
            dirty = True
            await flush(force=True)
            self.running = None
            await self._exec_state(cell_id, "idle")
            await self._set_status("idle")
        return {"cell_id": cell_id, "status": status, "execution_count": count,
                "outputs": [dict(o) for o in outputs]}

    async def _cancel_queue(self, reason: str) -> None:
        while not self.queue.empty():
            cell_id, fut = self.queue.get_nowait()
            if not fut.done():
                fut.set_result({"cell_id": cell_id, "status": "aborted", "outputs": [], "error": reason})
            await self._exec_state(cell_id, "idle")
        self.queued.clear()

    # ---------- events ----------
    async def _set_status(self, status: str) -> None:
        self.status = status
        await self.store.emit({"type": "kernel", "path": self.path, "status": status})

    async def _exec_state(self, cell_id: str, state: str) -> None:
        await self.store.emit({"type": "exec", "path": self.path, "id": cell_id, "state": state})


class KernelPool:
    def __init__(self, store: NotebookStore):
        self.store = store
        self.sessions: dict[str, KernelSession] = {}

    def get(self, path: str) -> KernelSession:
        key = self.store.get(path).path
        if key not in self.sessions:
            self.sessions[key] = KernelSession(self.store, key)
        return self.sessions[key]

    def state(self, path: str) -> dict:
        s = self.sessions.get(path)
        if not s:
            return {"status": "none", "running": None, "queued": []}
        return {"status": s.status, "running": s.running, "queued": list(s.queued)}

    async def drop(self, path: str) -> None:
        s = self.sessions.pop(path, None)
        if s:
            await s.shutdown()

    async def shutdown_all(self) -> None:
        await asyncio.gather(*(s.shutdown() for s in self.sessions.values()), return_exceptions=True)
        self.sessions.clear()
