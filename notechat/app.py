import base64
import hashlib
import json
import os
from pathlib import Path
import socket
import threading
import time
import tkinter as tk
from tkinter import scrolledtext
import uuid
from cryptography.fernet import Fernet

PORT = 54321
BROADCAST_IP = "255.255.255.255"
STORAGE_ROOT = Path.home() / ".notechat" / "rooms"
MAX_HISTORY_LOAD = 50

COMMANDS = [
    "/name",
    "/n",
    "/secret",
    "/join",
    "/r",
    "/j",
    "/who",
    "/w",
    "/online",
    "/history",
    "/h",
    "/share",
    "/s",
    "/me",
    "/clear",
    "/c",
    "/purge",
    "/panic",
    "/p",
    "/help",
    "/?",
]

BLUEJ_SAMPLE = """import java.util.Scanner;

public class LabProgram {
    public static void main(String[] args) {
        Scanner sc = new Scanner(System.in);
        System.out.print("Enter array size: ");
        int n = sc.nextInt();
        int[] arr = new int[n];

        for (int i = 0; i < n; i++) {
            arr[i] = sc.nextInt();
        }

        int sum = 0;
        for (int num : arr) {
            sum += num;
        }
        System.out.println("Sum = " + sum);
        sc.close();
    }
}
"""

PEER_PALETTE = [
    "#1b4f72",
    "#145a32",
    "#6c3483",
    "#7e5109",
    "#78281f",
    "#1f618d",
    "#117864",
    "#7d6608",
]


class NoteChat:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Untitled - Notepad")
        self.root.geometry("740x500")
        self.root.configure(bg="#f3f3f3")

        STORAGE_ROOT.mkdir(parents=True, exist_ok=True)

        self.state_lock = threading.Lock()
        self.username = os.getenv("USERNAME") or os.getenv("USER") or "Student"
        self.room_secret = "lobby"
        self.share_file: Path | None = None
        self.share_label = "UDP"
        self.last_file_pos = 0
        self.seen_ids: set[str] = set()
        self.peers: dict[str, float] = {}

        self.panic_mode = False
        self.unread_in_panic = False
        self.saved_chat_lines: list[tuple[str, str, str]] = []
        self.input_history: list[str] = []
        self.history_idx: int | None = None

        self._tab_matches: list[str] = []
        self._tab_idx: int = 0
        self._tab_prefix: str = ""

        self._build_menus()
        self._build_ui()
        self._bind_events()

        self._print_system("Room/ID: /name (/n), /secret (/r, /j), /who (/w)")
        self._print_system("View/Log: /history (/h [n]), /clear (/c), /purge, /me <text>")
        self._print_system("LAN/Stealth: /share (/s <path>), /panic (/p), [Esc] | Tab: autocomplete")
        self._load_room_history(self.room_secret, limit=MAX_HISTORY_LOAD)
        self._update_status_bar()

        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        self.sock.settimeout(0.5)
        self.sock.bind(("", PORT))

        threading.Thread(target=self._udp_listen_loop, daemon=True).start()
        threading.Thread(target=self._file_poll_loop, daemon=True).start()
        threading.Thread(target=self._heartbeat_loop, daemon=True).start()
        self._refresh_status_timer()

    def _build_menus(self):
        self.notepad_menu = tk.Menu(self.root)
        file_menu = tk.Menu(self.notepad_menu, tearoff=0)
        file_menu.add_command(label="Clear Page", command=self.clear_chat)
        file_menu.add_separator()
        file_menu.add_command(label="Exit", command=self.root.quit)
        self.notepad_menu.add_cascade(label="File", menu=file_menu)

        self.bluej_menu = tk.Menu(self.root)
        for label in ("Class", "Edit", "Tools", "Options", "Help"):
            m = tk.Menu(self.bluej_menu, tearoff=0)
            m.add_command(label="Compile", command=lambda: None)
            self.bluej_menu.add_cascade(label=label, menu=m)

        self.root.config(menu=self.notepad_menu)

    def _build_ui(self):
        self.status_bar = tk.Frame(self.root, bg="#eaeaea", height=24)
        self.status_bar.pack(fill=tk.X, side=tk.TOP)
        self.status_bar.pack_propagate(False)

        self.status_left = tk.Label(
            self.status_bar,
            text="",
            font=("Segoe UI", 8),
            bg="#eaeaea",
            fg="#4a4a4a",
            anchor="w",
        )
        self.status_left.pack(side=tk.LEFT, padx=10)

        self.status_right = tk.Label(
            self.status_bar,
            text="Esc: BlueJ",
            font=("Segoe UI", 8),
            bg="#eaeaea",
            fg="#6e6e6e",
            anchor="e",
        )
        self.status_right.pack(side=tk.RIGHT, padx=10)

        self.bluej_bar = tk.Frame(self.root, bg="#e1e1e1", bd=1, relief=tk.RAISED)
        for btn_text in ("Compile", "Undo", "Cut", "Copy", "Paste", "Find...", "Close"):
            tk.Button(
                self.bluej_bar,
                text=btn_text,
                font=("Segoe UI", 8),
                relief=tk.GROOVE,
                padx=6,
                pady=1,
                bg="#f0f0f0",
            ).pack(side=tk.LEFT, padx=2, pady=2)

        self.bluej_compile_label = tk.Label(
            self.bluej_bar,
            text="Class compiled - no syntax errors",
            font=("Segoe UI", 8),
            bg="#e1e1e1",
            fg="#333333",
        )
        self.bluej_compile_label.pack(side=tk.RIGHT, padx=8)

        self.input_frame = tk.Frame(self.root, bg="#f3f3f3", padx=6, pady=5)
        self.input_frame.pack(fill=tk.X, side=tk.BOTTOM)

        self.prompt_label = tk.Label(
            self.input_frame,
            text=">",
            font=("Consolas", 10, "bold"),
            bg="#f3f3f3",
            fg="#555555",
        )
        self.prompt_label.pack(side=tk.LEFT, padx=(0, 6))

        self.entry = tk.Entry(
            self.input_frame,
            font=("Consolas", 10),
            bg="#ffffff",
            fg="#111111",
            insertbackground="#111111",
            relief=tk.SOLID,
            bd=1,
        )
        self.entry.pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=3)
        self.entry.focus_set()

        self.text_area = scrolledtext.ScrolledText(
            self.root,
            wrap=tk.WORD,
            font=("Consolas", 10),
            bg="#ffffff",
            fg="#141414",
            insertbackground="#141414",
            bd=0,
            padx=10,
            pady=8,
            state=tk.DISABLED,
        )
        self.text_area.pack(expand=True, fill="both")

        self.text_area.tag_configure("ts", foreground="#888888", font=("Consolas", 9))
        self.text_area.tag_configure("sys", foreground="#666666", font=("Consolas", 9, "italic"))
        self.text_area.tag_configure("self_user", foreground="#0b5394", font=("Consolas", 10, "bold"))
        self.text_area.tag_configure("msg_body", foreground="#141414", font=("Consolas", 10))
        for idx, color in enumerate(PEER_PALETTE):
            self.text_area.tag_configure(f"peer_{idx}", foreground=color, font=("Consolas", 10, "bold"))

    def _bind_events(self):
        self.entry.bind("<Return>", self.on_enter)
        self.entry.bind("<Up>", self.on_history_up)
        self.entry.bind("<Down>", self.on_history_down)
        self.entry.bind("<Tab>", self.on_tab_complete)
        self.entry.bind("<Key>", self._reset_tab_state)
        self.root.bind("<Escape>", self.toggle_panic)

    def _reset_tab_state(self, event=None):
        if event and event.keysym != "Tab":
            self._tab_matches = []
            self._tab_idx = 0
            self._tab_prefix = ""

    def on_tab_complete(self, event):
        if self.panic_mode:
            return "break"

        current = self.entry.get()
        if not current.startswith("/") or " " in current:
            return "break"

        if not self._tab_matches or current != self._tab_matches[(self._tab_idx - 1) % len(self._tab_matches)]:
            prefix = current.lower()
            matches = [c for c in COMMANDS if c.startswith(prefix)]
            if not matches:
                return "break"
            self._tab_prefix = prefix
            self._tab_matches = matches
            self._tab_idx = 0

        choice = self._tab_matches[self._tab_idx]
        self._tab_idx = (self._tab_idx + 1) % len(self._tab_matches)

        self.entry.delete(0, tk.END)
        self.entry.insert(0, choice + " ")
        self.entry.icursor(tk.END)
        return "break"

    def _peer_tag(self, username: str) -> str:
        digest = hashlib.md5(username.encode("utf-8")).hexdigest()
        return f"peer_{int(digest[:8], 16) % len(PEER_PALETTE)}"

    def _room_history_path(self, secret: str) -> Path:
        room_hash = hashlib.sha256(secret.encode("utf-8")).hexdigest()[:16]
        return STORAGE_ROOT / f"{room_hash}.jsonl"

    def _persist_message(self, secret: str, pkt_id: str, sender: str, body: str, ts_str: str):
        path = self._room_history_path(secret)
        record = json.dumps({
            "id": pkt_id,
            "ts": ts_str,
            "u": sender,
            "m": body,
        })
        with self.state_lock:
            try:
                STORAGE_ROOT.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as f:
                    f.write(record + "\n")
            except Exception:
                pass

    def _load_room_history(self, secret: str, limit: int = MAX_HISTORY_LOAD):
        path = self._room_history_path(secret)
        if not path.exists():
            return

        with self.state_lock:
            current_user = self.username
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except Exception:
                return

        recent = lines[-limit:] if limit > 0 else lines
        loaded_count = 0

        for raw in recent:
            raw = raw.strip()
            if not raw:
                continue
            try:
                item = json.loads(raw)
            except Exception:
                continue
            if not isinstance(item, dict):
                continue

            pkt_id = item.get("id")
            sender = str(item.get("u") or "Unknown")
            body = str(item.get("m") or "")
            ts_str = str(item.get("ts") or time.strftime("%H:%M"))

            with self.state_lock:
                if isinstance(pkt_id, str):
                    self.seen_ids.add(pkt_id)

            tag = "self_user" if sender == current_user else self._peer_tag(sender)
            self._append_rendered(tag, f"{sender}: {body}", ts_str=ts_str)
            loaded_count += 1

        if loaded_count:
            self._print_system(f"Loaded {loaded_count} stored message(s) for this room.")

    def _purge_room_history(self, secret: str):
        path = self._room_history_path(secret)
        with self.state_lock:
            try:
                if path.exists():
                    path.unlink()
            except Exception:
                pass

    def _get_cipher_for_secret(self, secret: str) -> Fernet:
        digest = hashlib.sha256(secret.encode("utf-8")).digest()
        return Fernet(base64.urlsafe_b64encode(digest))

    def _encrypt_packet(self, secret: str, username: str, kind: str, text: str = "") -> bytes:
        payload = json.dumps({
            "id": str(uuid.uuid4()),
            "k": kind,
            "u": username,
            "m": text,
        })
        return self._get_cipher_for_secret(secret).encrypt(payload.encode("utf-8"))

    def _decrypt_with_secret(self, secret: str, token: bytes) -> dict | None:
        try:
            raw = self._get_cipher_for_secret(secret).decrypt(token).decode("utf-8")
            obj = json.loads(raw)
            return obj if isinstance(obj, dict) else None
        except Exception:
            return None

    def _append_rendered(self, tag: str, text: str, ts_str: str | None = None):
        ts = ts_str or time.strftime("%H:%M")
        self.text_area.config(state=tk.NORMAL)
        self.text_area.insert(tk.END, f"[{ts}] ", "ts")
        if tag == "sys":
            self.text_area.insert(tk.END, f"{text}\n", "sys")
        elif ":" in text:
            sender, body = text.split(":", 1)
            self.text_area.insert(tk.END, sender, tag)
            self.text_area.insert(tk.END, f":{body}\n", "msg_body")
        else:
            self.text_area.insert(tk.END, f"{text}\n", "msg_body")
        self.text_area.config(state=tk.DISABLED)
        self.text_area.see(tk.END)

    def _print_system(self, line: str):
        ts = time.strftime("%H:%M")
        if self.panic_mode:
            self.saved_chat_lines.append(("sys", line, ts))
            return
        self._append_rendered("sys", line, ts_str=ts)

    def _print_message(self, sender: str, body: str, is_self: bool, ts_str: str | None = None):
        ts = ts_str or time.strftime("%H:%M")
        tag = "self_user" if is_self else self._peer_tag(sender)
        formatted = f"{sender}: {body}"
        if self.panic_mode:
            self.saved_chat_lines.append((tag, formatted, ts))
            if not is_self:
                self.unread_in_panic = True
                self.bluej_compile_label.config(text="Class compiled - no syntax errors.")
            return
        self._append_rendered(tag, formatted, ts_str=ts)

    def clear_chat(self):
        if self.panic_mode:
            self.saved_chat_lines.clear()
            return
        self.text_area.config(state=tk.NORMAL)
        self.text_area.delete("1.0", tk.END)
        self.text_area.config(state=tk.DISABLED)

    def toggle_panic(self, event=None):
        self.panic_mode = not self.panic_mode
        if self.panic_mode:
            self.status_bar.pack_forget()
            self.input_frame.pack_forget()
            self.root.title("BlueJ:  LabProgram - LabAssignment")
            self.root.config(menu=self.bluej_menu)
            self.bluej_bar.pack(before=self.text_area, fill=tk.X)

            self.text_area.config(state=tk.NORMAL, font=("Monospaced", 11), bg="#ffffff", fg="#000000")
            self.text_area.delete("1.0", tk.END)
            self.text_area.insert("1.0", BLUEJ_SAMPLE)
            self.text_area.config(state=tk.DISABLED)
        else:
            self.unread_in_panic = False
            self.bluej_compile_label.config(text="Class compiled - no syntax errors")
            self.bluej_bar.pack_forget()
            self.root.title("Untitled - Notepad")
            self.root.config(menu=self.notepad_menu)
            self.status_bar.pack(before=self.text_area, fill=tk.X, side=tk.TOP)
            self.input_frame.pack(side=tk.BOTTOM, fill=tk.X)

            self.text_area.config(state=tk.NORMAL, font=("Consolas", 10), bg="#ffffff", fg="#141414")
            self.text_area.delete("1.0", tk.END)
            for tag, text, ts in self.saved_chat_lines:
                self._append_rendered(tag, text, ts_str=ts)
            self.saved_chat_lines.clear()
            self.text_area.config(state=tk.DISABLED)
            self.entry.focus_set()
        return "break"

    def on_history_up(self, event):
        if not self.input_history:
            return "break"
        if self.history_idx is None:
            self.history_idx = len(self.input_history) - 1
        else:
            self.history_idx = max(0, self.history_idx - 1)
        self.entry.delete(0, tk.END)
        self.entry.insert(0, self.input_history[self.history_idx])
        return "break"

    def on_history_down(self, event):
        if not self.input_history or self.history_idx is None:
            return "break"
        if self.history_idx < len(self.input_history) - 1:
            self.history_idx += 1
            self.entry.delete(0, tk.END)
            self.entry.insert(0, self.input_history[self.history_idx])
        else:
            self.history_idx = None
            self.entry.delete(0, tk.END)
        return "break"

    def _send_packet(self, kind: str, text: str = ""):
        with self.state_lock:
            secret = self.room_secret
            user = self.username
            share_file = self.share_file

        token = self._encrypt_packet(secret, user, kind, text)
        try:
            self.sock.sendto(token, (BROADCAST_IP, PORT))
        except Exception:
            pass

        if share_file:
            with self.state_lock:
                try:
                    with share_file.open("ab") as f:
                        f.write(token + b"\n")
                        f.flush()
                except Exception:
                    pass

    def _handle_incoming(self, token: bytes):
        with self.state_lock:
            secret = self.room_secret
            current_user = self.username

        obj = self._decrypt_with_secret(secret, token)
        if not obj:
            return

        pkt_id = obj.get("id")
        kind = obj.get("k")
        sender = str(obj.get("u") or "Unknown")
        body = str(obj.get("m") or "")

        if not isinstance(pkt_id, str) or kind not in ("msg", "ping"):
            return

        with self.state_lock:
            if pkt_id in self.seen_ids:
                return
            self.seen_ids.add(pkt_id)
            if len(self.seen_ids) > 4000:
                self.seen_ids.clear()
            self.peers[sender] = time.time()

        if kind == "msg":
            ts_str = time.strftime("%H:%M")
            self._persist_message(secret, pkt_id, sender, body, ts_str)
            self.root.after(0, self._print_message, sender, body, sender == current_user, ts_str)
        self.root.after(0, self._update_status_bar)

    def _dispatch_command(self, raw: str) -> bool:
        if not raw.startswith("/"):
            return False

        parts = raw[1:].strip().split(maxsplit=1)
        cmd = parts[0].lower() if parts else ""
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd in ("name", "n"):
            if not arg:
                self._print_system("Usage: /name <nick>  (alias: /n)")
                return True
            with self.state_lock:
                self.username = arg
                self.peers[arg] = time.time()
            self._print_system(f"Identity -> {arg}")
            self._send_packet("ping")
            self._update_status_bar()
            return True

        if cmd in ("secret", "join", "r", "j"):
            if not arg:
                self._print_system("Usage: /secret <code>  (aliases: /join, /r, /j)")
                return True
            with self.state_lock:
                self.room_secret = arg
                self.seen_ids.clear()
                self.peers.clear()
                self.peers[self.username] = time.time()
            self.clear_chat()
            label = "JOINT (lobby)" if arg == "lobby" else "PRIVATE ROOM"
            self._print_system(f"Room -> {label}")
            self._load_room_history(arg, limit=MAX_HISTORY_LOAD)
            self._send_packet("ping")
            self._update_status_bar()
            return True

        if cmd in ("who", "w", "online"):
            now = time.time()
            with self.state_lock:
                self.peers[self.username] = now
                active = sorted([u for u, ts in self.peers.items() if now - ts < 15])
            self._print_system(f"Active ({len(active)}): {', '.join(active)}")
            return True

        if cmd in ("history", "h"):
            limit = MAX_HISTORY_LOAD
            if arg.isdigit():
                limit = max(1, min(500, int(arg)))
            self.clear_chat()
            with self.state_lock:
                secret = self.room_secret
            self._load_room_history(secret, limit=limit)
            return True

        if cmd in ("share", "s"):
            if not arg:
                self._print_system("Usage: /share <folder_path>  (alias: /s)")
                return True
            folder = Path(arg)
            try:
                folder.mkdir(parents=True, exist_ok=True)
                target = folder / ".sys_cache.dat"
                size = target.stat().st_size if target.exists() else 0
                with self.state_lock:
                    self.share_file = target
                    self.share_label = f"UDP+Share ({folder.name or folder})"
                    self.last_file_pos = size
                self._print_system(f"Relay -> {folder}")
                self._send_packet("ping")
                self._update_status_bar()
            except Exception as e:
                self._print_system(f"Share error: {e}")
            return True

        if cmd == "me":
            if not arg:
                self._print_system("Usage: /me <action>")
                return True
            with self.state_lock:
                user = self.username
            self._send_packet("msg", f"* {user} {arg}")
            return True

        if cmd in ("clear", "c"):
            self.clear_chat()
            return True

        if cmd == "purge":
            with self.state_lock:
                secret = self.room_secret
            self._purge_room_history(secret)
            self.clear_chat()
            self._print_system("Screen cleared and room storage purged.")
            return True

        if cmd in ("panic", "p"):
            self.toggle_panic()
            return True

        if cmd in ("help", "?"):
            self._print_system("Room/ID: /name (/n), /secret (/r, /j), /who (/w)")
            self._print_system("View/Log: /history (/h [n]), /clear (/c), /purge, /me <text>")
            self._print_system("LAN/Stealth: /share (/s <path>), /panic (/p), [Esc]")
            return True

        self._print_system(f"Unknown command '/{cmd}'. Type /help or /? for commands.")
        return True

    def on_enter(self, event):
        if self.panic_mode:
            return "break"

        msg = self.entry.get().strip()
        self.entry.delete(0, tk.END)
        self.history_idx = None
        self._tab_matches = []

        if not msg:
            return "break"

        self.input_history.append(msg)
        if len(self.input_history) > 100:
            self.input_history.pop(0)

        if not self._dispatch_command(msg):
            self._send_packet("msg", msg)

        return "break"

    def _update_status_bar(self):
        if self.panic_mode:
            return
        now = time.time()
        with self.state_lock:
            room_label = "lobby" if self.room_secret == "lobby" else "private"
            user = self.username
            transport = self.share_label
            active_count = sum(1 for ts in self.peers.values() if now - ts < 15)
            if active_count == 0:
                active_count = 1
        self.status_left.config(
            text=f"Room: {room_label}   |   Peers: {active_count}   |   {transport}"
        )
        self.prompt_label.config(text=f"{user} >")

    def _refresh_status_timer(self):
        self._update_status_bar()
        self.root.after(3000, self._refresh_status_timer)

    def _udp_listen_loop(self):
        while True:
            try:
                data, _ = self.sock.recvfrom(16384)
                if data:
                    self._handle_incoming(data)
            except socket.timeout:
                continue
            except Exception:
                time.sleep(0.1)

    def _file_poll_loop(self):
        while True:
            with self.state_lock:
                share_file = self.share_file
                pos = self.last_file_pos

            if share_file and share_file.exists():
                try:
                    size = share_file.stat().st_size
                    if size < pos:
                        pos = 0
                    if size > pos:
                        with share_file.open("rb") as f:
                            f.seek(pos)
                            chunk = f.read(size - pos)
                        last_nl = chunk.rfind(b"\n")
                        if last_nl != -1:
                            complete_part = chunk[:last_nl]
                            new_pos = pos + last_nl + 1
                            for line in complete_part.splitlines():
                                token = line.strip()
                                if token:
                                    self._handle_incoming(token)
                            with self.state_lock:
                                if self.share_file == share_file:
                                    self.last_file_pos = new_pos
                except Exception:
                    pass
            time.sleep(0.5)

    def _heartbeat_loop(self):
        while True:
            self._send_packet("ping")
            time.sleep(5)


def main():
    root = tk.Tk()
    NoteChat(root)
    root.mainloop()


if __name__ == "__main__":
    main()
