#!/usr/bin/env python3
"""CLOUDSHIELD demo traffic (LOCALHOST ONLY): warmup -> sustained flood -> cooldown.

Usage (from F:\\Mini_project):
  backend\\.venv\\Scripts\\python.exe scripts\\demo_traffic.py
  backend\\.venv\\Scripts\\python.exe scripts\\demo_traffic.py --duration 60 --attackers 3 --threads 40
"""
import argparse
import collections
import http.client
import random
import sys
import threading
import time

ALLOWED_HOSTS = {"localhost", "127.0.0.1"}
LEGIT_PATHS = ["/", "/api/items", "/search"]
BLOCKED = (429, 403, 503)


class Stats:
    def __init__(self):
        self.lock = threading.Lock()
        self.attack = collections.defaultdict(collections.Counter)
        self.legit = collections.defaultdict(collections.Counter)

    def add(self, kind, sec, code):
        with self.lock:
            getattr(self, kind)[sec][code] += 1

    def get(self, kind, sec):
        with self.lock:
            return dict(getattr(self, kind).get(sec, {}))


def hit(state, host, port, path, ip):
    try:
        if state.get("conn") is None:
            state["conn"] = http.client.HTTPConnection(host, port, timeout=5)
        state["conn"].request("GET", path, headers={"X-Forwarded-For": ip})
        resp = state["conn"].getresponse()
        resp.read()
        return resp.status
    except Exception:
        try:
            state["conn"].close()
        except Exception:
            pass
        state["conn"] = None
        return 0


def legit_worker(args, ip, stop_at, t0, stats):
    state = {}
    while time.time() < stop_at:
        path = random.choice(LEGIT_PATHS)
        code = hit(state, args.host, args.port, path, ip)
        if code == 0:  # stale keep-alive connection after an nginx reload; browsers retry once
            code = hit(state, args.host, args.port, path, ip)
        stats.add("legit", int(time.time() - t0), code)
        time.sleep(random.uniform(2.0, 5.0))

        

def attack_worker(args, ips, start_at, stop_at, t0, stats):
    while time.time() < start_at:
        time.sleep(0.05)
    state = {}
    while time.time() < stop_at:
        code = hit(state, args.host, args.port, args.path, random.choice(ips))
        stats.add("attack", int(time.time() - t0), code)


def fmt(counter):
    if not counter:
        return "-"
    return " ".join(f"{c}:{n}" for c, n in sorted(counter.items()))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--path", default="/search", help="endpoint the attackers hammer")
    ap.add_argument("--warmup", type=int, default=20)
    ap.add_argument("--duration", type=int, default=60, help="attack seconds")
    ap.add_argument("--cooldown", type=int, default=40)
    ap.add_argument("--attackers", type=int, default=3, help="number of spoofed attacker IPs")
    ap.add_argument("--threads", type=int, default=40)
    ap.add_argument("--legit-users", type=int, default=40)
    args = ap.parse_args()

    if args.host not in ALLOWED_HOSTS:
        sys.exit("Refusing: this tool only targets localhost / 127.0.0.1 (your own lab).")

    stats = Stats()
    t0 = time.time()
    attack_start = t0 + args.warmup
    attack_end = attack_start + args.duration
    end = attack_end + args.cooldown
    attacker_ips = [f"10.9.9.{i + 1}" for i in range(args.attackers)]

    threads = []
    for i in range(args.legit_users):
        threads.append(threading.Thread(
            target=legit_worker, args=(args, f"10.20.0.{i + 1}", end, t0, stats), daemon=True))
    for _ in range(args.threads):
        threads.append(threading.Thread(
            target=attack_worker, args=(args, attacker_ips, attack_start, attack_end, t0, stats), daemon=True))
    for t in threads:
        t.start()

    print(f"Warmup {args.warmup}s -> attack {args.duration}s on {args.path} from {attacker_ips} -> cooldown {args.cooldown}s")
    total = args.warmup + args.duration + args.cooldown
    for sec in range(total):
        time.sleep(max(0.0, t0 + sec + 1.2 - time.time()))
        if sec < args.warmup:
            phase = "warmup"
        elif sec < args.warmup + args.duration:
            phase = "ATTACK"
        else:
            phase = "cooldown"
        print(f"t={sec:3d}s {phase:8s} attackers[{fmt(stats.get('attack', sec))}]  legit[{fmt(stats.get('legit', sec))}]")

    time.sleep(2)
    a_lo, a_hi = args.warmup, args.warmup + args.duration
    first_block = None
    for sec in range(a_lo, a_hi):
        if any(stats.get("attack", sec).get(c) for c in BLOCKED):
            first_block = sec - a_lo
            break
    legit_total = legit_ok = 0
    for sec in range(a_lo, a_hi):
        for code, n in stats.get("legit", sec).items():
            legit_total += n
            if 0 < code < 400:
                legit_ok += n
    tail_total = tail_blocked = 0
    for sec in range(max(a_lo, a_hi - 20), a_hi):
        for code, n in stats.get("attack", sec).items():
            tail_total += n
            if code in BLOCKED:
                tail_blocked += n

    print("\n=========== SUMMARY ===========")
    if first_block is None:
        print("Attackers were NEVER blocked (no 429/403/503 seen).")
    else:
        print(f"First block seen by attackers: {first_block}s after attack start")
    if tail_total:
        print(f"Attacker requests blocked in last 20s of attack: {100 * tail_blocked / tail_total:.0f}%")
    if legit_total:
        print(f"Legit success during attack: {100 * legit_ok / legit_total:.1f}% ({legit_ok}/{legit_total})")
    print("===============================")


if __name__ == "__main__":
    main()