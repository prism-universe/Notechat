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


class NoteChat:
    def __init__(self, root):
        self.root = root
        self.root.title("Untitled - Notepad")
        self.root.geometry("720x480")

        self.username = os.getenv("USERNAME") or os.getenv("USER") or "Student"
        self.room_secret = "lobby"
        self.share_file: Path | None = None
        self.last_file_pos = 0
        self.seen_ids = set()
        self.peers = {}  # {username: last_seen_timestamp}
        self.panic_mode = False
        self.saved_chat = ""

        # Notepad Menu
        self.notepad_menu = tk.Menu(root)
        file_menu = tk.Menu(self.notepad_menu, tearoff=0)
        file_menu.add_command(label="Clear Page", command=self.clear_chat)
        file_menu.add_separator()
        file_menu.add_command(label="Exit", command=root.quit)
        self.notepad_menu.add_cascade(label="File", menu=file_menu)

        # Fake BlueJ Menu
        self.bluej_menu = tk.Menu(root)
        for label in ("Class", "Edit", "Tools", "Options", "Help"):
            m = tk.Menu(self.bluej_menu, tearoff=0)
            m.add_command(label="Compile", command=lambda: None)
            self.bluej_menu.add_cascade(label=label, menu=m)

        # Fake BlueJ Top Toolbar (hidden initially)
        self.bluej_bar = tk.Frame(root, bg="#e1e1e1", bd=1, relief=tk.RAISED)
        for btn_text in ("Compile", "Undo", "Cut", "Copy", "Paste", "Find...", "Close"):
            tk.Button(
                self.bluej_bar, text=btn_text, font=("Segoe UI", 8),
                relief=tk.GROOVE, padx=6, pady=1, bg="#f0f0f0"
            ).pack(side=tk.LEFT, padx=2, pady=2)
        tk.Label(
            self.bluej_bar, text="Class compiled - no syntax errors",
            font=("Segoe UI", 8), bg="#e1e1e1", fg="#333333"
        ).pack(side=tk.RIGHT, padx=8)

        root.config(menu=self.notepad_menu)

        # Main Text Area
        self.text_area = scrolledtext.ScrolledText(
            root, wrap=tk.WORD, font=("Consolas", 11), bg="white", fg="black", bd=0
        )
        self.text_area.pack(expand=True, fill="both", padx=4, pady=4)
        self.text_area.bind("<Return>", self.on_enter)
        root.bind("<Escape>", self.toggle_panic)

        self.write_line("Commands: /name <nick> | /secret <code> | /who | /share <folder_path> | /clear")
        self.write_line("Hotkey: Press [Esc] anytime to switch to BlueJ editor.")
        self.write_line("Room: JOINT (lobby)\n" + "-" * 65)

        # UDP Socket Setup
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        self.sock.bind(("", PORT))

        threading.Thread(target=self.udp_listen_loop, daemon=True).start()
        threading.Thread(target=self.file_poll_loop, daemon=True).start()
        threading.Thread(target=self.heartbeat_loop, daemon=True).start()

    def _get_cipher(self) -> Fernet:
        digest = hashlib.sha256(self.room_secret.encode()).digest()
        return Fernet(base64.urlsafe_b64encode(digest))

    def encrypt_packet(self, kind: str, text: str = "") -> bytes:
        payload = json.dumps({
            "id": str(uuid.uuid4()),
            "k": kind,
            "u": self.username,
            "m": text,
        })
        return self._get_cipher().encrypt(payload.encode())

    def decrypt_packet(self, token: bytes):
        try:
            raw = self._get_cipher().decrypt(token).decode()
            return json.loads(raw)
        except Exception:
            return None

    def toggle_panic(self, event=None):
        self.panic_mode = not self.panic_mode
        if self.panic_mode:
            self.saved_chat = self.text_area.get("1.0", tk.END)
            self.root.title("BlueJ:  LabProgram - LabAssignment")
            self.root.config(menu=self.bluej_menu)
            self.bluej_bar.pack(before=self.text_area, fill=tk.X)
            self.text_area.config(font=("Monospaced", 11), bg="#ffffff")
            self.text_area.delete("1.0", tk.END)
            self.text_area.insert("1.0", BLUEJ_SAMPLE)
        else:
            self.bluej_bar.pack_forget()
            self.root.title("Untitled - Notepad")
            self.root.config(menu=self.notepad_menu)
            self.text_area.config(font=("Consolas", 11), bg="white")
            self.text_area.delete("1.0", tk.END)
            self.text_area.insert("1.0", self.saved_chat.rstrip("\n") + "\n")
            self.text_area.see(tk.END)
        return "break"

    def write_line(self, line: str):
        if self.panic_mode:
            self.saved_chat += line + "\n"
            return
        self.text_area.insert(tk.END, line + "\n")
        self.text_area.see(tk.END)

    def clear_chat(self):
        if not self.panic_mode:
            self.text_area.delete("1.0", tk.END)

    def send_packet(self, kind: str, text: str = ""):
        token = self.encrypt_packet(kind, text)
        # 1. Instant UDP broadcast
        try:
            self.sock.sendto(token, (BROADCAST_IP, PORT))
        except Exception:
            pass
        # 2. Shared-folder fallback relay
        if self.share_file:
            try:
                with self.share_file.open("ab") as f:
                    f.write(token + b"\n")
                    f.flush()
            except Exception:
                pass

    def handle_incoming(self, token: bytes):
        obj = self.decrypt_packet(token)
        if not obj:
            return
        pkt_id = obj.get("id")
        if pkt_id in self.seen_ids:
            return
        self.seen_ids.add(pkt_id)
        if len(self.seen_ids) > 2000:
            self.seen_ids.clear()

        sender = obj.get("u", "Unknown")
        self.peers[sender] = time.time()

        if obj.get("k") == "msg":
            self.root.after(0, self.write_line, f"{sender}: {obj.get('m', '')}")

    def on_enter(self, event):
        if self.panic_mode:
            return

        line_idx = self.text_area.index("insert linestart")
        msg = self.text_area.get(line_idx, "insert lineend").strip()
        self.text_area.delete(line_idx, "insert lineend")

        if not msg:
            return "break"

        if msg.startswith("/name "):
            self.username = msg.split(" ", 1)[1].strip()
            self.peers[self.username] = time.time()
            self.write_line(f"* Name set to: {self.username}")
            self.send_packet("ping")

        elif msg.startswith("/secret "):
            self.room_secret = msg.split(" ", 1)[1].strip()
            self.peers.clear()
            self.peers[self.username] = time.time()
            self.clear_chat()
            label = "JOINT (lobby)" if self.room_secret == "lobby" else "PRIVATE 1-ON-1 ROOM"
            self.write_line(f"* Switched to {label}")
            self.send_packet("ping")

        elif msg == "/who":
            now = time.time()
            self.peers[self.username] = now
            active = [u for u, ts in self.peers.items() if now - ts < 15]
            self.write_line(f"* Online in this room ({len(active)}): {', '.join(sorted(active))}")

        elif msg.startswith("/share "):
            folder = Path(msg.split(" ", 1)[1].strip())
            try:
                folder.mkdir(parents=True, exist_ok=True)
                self.share_file = folder / ".sys_cache.dat"
                self.last_file_pos = self.share_file.stat().st_size if self.share_file.exists() else 0
                self.write_line(f"* Shared-folder relay active: {folder}")
                self.send_packet("ping")
            except Exception as e:
                self.write_line(f"* Could not open shared folder: {e}")

        elif msg == "/clear":
            self.clear_chat()

        else:
            self.send_packet("msg", msg)

        return "break"

    def udp_listen_loop(self):
        while True:
            try:
                data, _ = self.sock.recvfrom(8192)
                self.handle_incoming(data)
            except Exception:
                pass

    def file_poll_loop(self):
        while True:
            if self.share_file and self.share_file.exists():
                try:
                    size = self.share_file.stat().st_size
                    if size < self.last_file_pos:
                        self.last_file_pos = 0
                    if size > self.last_file_pos:
                        with self.share_file.open("rb") as f:
                            f.seek(self.last_file_pos)
                            for line in f:
                                line = line.strip()
                                if line:
                                    self.handle_incoming(line)
                            self.last_file_pos = f.tell()
                except Exception:
                    pass
            time.sleep(0.6)

    def heartbeat_loop(self):
        while True:
            self.send_packet("ping")
            time.sleep(5)


def main():
    root = tk.Tk()
    NoteChat(root)
    root.mainloop()


if __name__ == "__main__":
    main()
