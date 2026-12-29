"""End-to-end check of multi-agent contract review on a throwaway stack.

    python tests/run_multi_agent_review_it.py [--hold]

Real parts: Java, FastAPI, PostgreSQL/pgvector (tmpfs), Redis, MinIO.
The model provider is a local OpenAI-compatible stub, so failures are reproducible.
Set MA_IT_JAVA_HOME and MA_IT_MVN when the toolchain lives elsewhere. Ports are allocated at run time, `.env` files
are never read and only containers created here are removed. --hold keeps the
stack and a Vite dev server up until tests/_integration/multi-agent/stop exists.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import psycopg

os.environ["AGENT_DISABLE_DOTENV"] = "1"
TESTS = Path(__file__).resolve().parent
PY_DIR, ROOT = TESTS.parent, TESTS.parents[1]
sys.path[:0] = [str(PY_DIR), str(TESTS)]

import run_day109_live as live  # noqa: E402
import test_contract_review_multi_agent as fx  # noqa: E402
from run_day110_review import applied_value, auth, parse_sse, review_event, scrub  # noqa: E402

OUT = TESTS / "_integration" / "multi-agent"
DB = "it_multi_agent"
LABEL = "enterprise-agent.purpose=multi-agent-it"
FOREIGN = "乙租户专属标记XYZ"

TERM = "本合同履行期限为二〇二七年一月一日至十二月三十一日。"
FILLER = "双方本着平等自愿的原则就日常沟通事项保持联系并互相配合。" * 30
CLAUSES = {"payment": fx.PAY, "liability": fx.BREACH, "confidentiality": fx.SECRET, "term": TERM}
TITLES = {"payment": "付款", "liability": "违约", "confidentiality": "保密", "term": "期限"}


def clause_reply(p):
    return {"clauses": [{"category": k, "title": TITLES[k], "obligation": f"{TITLES[k]}相关义务",
                         "ref": fx._find(p, x), "excerpt": x} for k, x in CLAUSES.items() if fx._find(p, x)]}


def check_reply(p):
    out = []
    for c in p["checks"]:
        key = c["check_id"]
        text = CLAUSES.get(key, "\0")
        ref = fx._find(p, text)
        status = ("attention" if key == "payment" else "satisfied") if ref else "missing"
        out.append({"check_id": key, "status": status, "finding": f"{c['title']}核查结论", "recommendation": "请人工复核",
                    "ref": ref or "", "excerpt": text if ref else ""})
    return {"checks": out}


def legacy_reply(prompt):
    risks = []
    for cid, idx, text in re.findall(r"chunk_id: (\S+)\nchunk_index: (\d+)\ntext:\n(.*?)(?=\n\nchunk_id:|\Z)", prompt, re.S):
        if fx.BREACH in text:
            risks = [{"risk_level": "high", "risk_category": "违约金", "risk_description": "违约金过高",
                      "original_text": fx.BREACH, "chunk_id": cid, "chunk_index": int(idx), "confidence": 0.9}]
    return {"risks": risks}


def embed(text: str) -> list[float]:
    vec = [0.0] * 1024
    vec[0] = 0.01
    for i in range(len(text) - 1):
        vec[zlib.crc32(text[i:i + 2].encode()) % 1024] += 1.0
    norm = math.sqrt(sum(v * v for v in vec))
    return [round(v / norm, 5) for v in vec]


class Provider:
    def __init__(self):
        self.reset()
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, status, body):
                data = json.dumps(body).encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except ConnectionError:
                    pass  # The client gave up on an intentionally slow reply.

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path.endswith("/embeddings"):
                    provider.embeddings += 1
                    return self.reply(200, {"model": body["model"], "data": [
                        {"index": i, "embedding": embed(t)} for i, t in enumerate(body["input"])]})
                status, content = provider.chat(body)
                if status != 200:
                    return self.reply(status, {"error": "injected"})
                self.reply(200, {"model": body["model"], "choices": [{"message": {"content": content}}]})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"

    def reset(self, fail=(), delay=0.0):
        self.fail, self.delay, self.calls, self.embeddings = set(fail), delay, [], 0

    def chat(self, body):
        system, user = (m["content"] for m in body["messages"])
        role = fx.ROLES[system]
        self.calls.append((role, user))
        time.sleep(self.delay)
        if role in self.fail:
            return 500, ""
        if role == "legacy":
            reply = legacy_reply(user)
        else:
            handler = {"clause": clause_reply, "check": check_reply}.get(role) or fx.DEFAULTS[role]
            reply = handler(json.loads(user))
        return 200, json.dumps(reply, ensure_ascii=False)

    def roles(self):
        return [r for r, _ in self.calls]


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def contract_text(marker=""):
    return "\n\n".join([f"技术服务合同{marker}。{fx.PAY}{FILLER}", f"{fx.BREACH}{FILLER}", f"{fx.SECRET}{TERM}"])


class Stack:
    def __init__(self):
        self.tag = f"ma-it-{uuid4().hex[:6]}"
        self.containers, self.procs = [], []
        names = ["ADMIN", "BUSINESS_MIGRATOR", "BUSINESS_APP", "AGENT_MIGRATOR", "AGENT_APP", "REDIS", "MINIO", "TOKEN", "JWT"]
        self.s = {n: secrets.token_hex(32 if n == "JWT" else 20) for n in names}
        self.pg, self.redis, self.minio, self.java, self.py = (port() for _ in range(5))
        self.provider = Provider()

    def docker(self, *args):
        return subprocess.run(["docker", *args], capture_output=True, text=True, encoding="utf-8", errors="replace")

    def container(self, suffix, *args):
        name = f"{self.tag}-{suffix}"
        done = self.docker("run", "-d", "--rm", "--name", name, "--label", LABEL, *args)
        if done.returncode:
            raise SystemExit(f"{suffix} 启动失败: {done.stderr[-200:]}")
        self.containers.append(name)

    def spawn(self, name, cmd, cwd, env):
        base = scrub(os.environ)
        for key in [k for k in base if k.endswith(("_KEY", "_TOKEN", "_PASSWORD", "_SECRET")) or k.startswith(("SPRING", "ENTERPRISE", "CHAT", "CONTRACT", "SERVER"))]:
            base.pop(key)
        base.update({k: str(v) for k, v in env.items()})
        log = open(OUT / f"{name}.log", "ab")
        proc = subprocess.Popen(cmd, cwd=cwd, env=base, stdout=log, stderr=subprocess.STDOUT)
        self.procs.append(proc)
        return proc

    def connect(self, user="it_admin", key="ADMIN"):
        return psycopg.connect(host="127.0.0.1", port=self.pg, dbname=DB, user=user, password=self.s[key], autocommit=True, connect_timeout=5)

    def up(self):
        init = OUT / "init"
        init.mkdir(parents=True, exist_ok=True)
        (init / "01-init.sh").write_bytes((ROOT / "database/postgres/init/01-init.sh").read_bytes().replace(b"\r\n", b"\n"))
        env = ["-e", f"POSTGRES_DB={DB}", "-e", "POSTGRES_USER=it_admin", "-e", f"POSTGRES_PASSWORD={self.s['ADMIN']}"]
        for role in ("BUSINESS_MIGRATOR", "BUSINESS_APP", "AGENT_MIGRATOR", "AGENT_APP"):
            env += ["-e", f"{role}_PASSWORD={self.s[role]}"]
        self.container("pg", *env, "--tmpfs", "/var/lib/postgresql/data:rw", "-v", f"{init}:/docker-entrypoint-initdb.d:ro",
                       "-p", f"127.0.0.1:{self.pg}:5432", "pgvector/pgvector:0.8.7-pg16")
        self.container("redis", "-p", f"127.0.0.1:{self.redis}:6379", "redis:7.4.12-alpine",
                       "redis-server", "--requirepass", self.s["REDIS"], "--save", "")
        self.container("minio", "-e", "MINIO_ROOT_USER=itminio", "-e", f"MINIO_ROOT_PASSWORD={self.s['MINIO']}",
                       "--tmpfs", "/data:rw", "-p", f"127.0.0.1:{self.minio}:9000", live.MINIO_IMAGE, "server", "/data")
        for _ in range(60):
            try:
                self.db = self.connect()
                break
            except psycopg.OperationalError:
                time.sleep(1)
        else:
            raise SystemExit("PostgreSQL 未就绪")
        common = {"POSTGRES_HOST": "127.0.0.1", "POSTGRES_PORT": self.pg, "POSTGRES_DB": DB, "REDIS_HOST": "127.0.0.1",
                  "REDIS_PORT": self.redis, "REDIS_PASSWORD": self.s["REDIS"], "AGENT_INTERNAL_TOKEN": self.s["TOKEN"]}
        java_home = os.environ.get("MA_IT_JAVA_HOME") or str(live.JAVA.parent.parent)
        mvn = os.environ.get("MA_IT_MVN") or (str(live.MVN) if live.MVN.exists() else shutil.which("mvn"))
        self.spawn("java", [mvn, "-q", "spring-boot:run"], live.JAVA_DIR, {
            **common, "JAVA_HOME": java_home, "PATH": f"{java_home}/bin{os.pathsep}{os.environ['PATH']}",
            "SPRING_PROFILES_ACTIVE": "dev", "SERVER_PORT": self.java, "SERVER_ADDRESS": "127.0.0.1", "JWT_SECRET": self.s["JWT"],
            "BUSINESS_APP_PASSWORD": self.s["BUSINESS_APP"], "BUSINESS_MIGRATOR_PASSWORD": self.s["BUSINESS_MIGRATOR"],
            "MINIO_ENDPOINT": f"http://127.0.0.1:{self.minio}", "MINIO_ROOT_USER": "itminio",
            "MINIO_ROOT_PASSWORD": self.s["MINIO"], "MINIO_BUCKET": "it-multi-agent",
            "AGENT_SERVICE_BASE_URL": f"http://127.0.0.1:{self.py}", "ENTERPRISE_MEMORY_AUTHORIZATION_MODE": "legacy",
            # A short legacy limit proves multi-agent start uses its own client.
            "AGENT_SERVICE_STREAM_READ_TIMEOUT": "4s", "AGENT_MULTI_AGENT_READ_TIMEOUT": "60s"})
        self.py_env = {**common, "AGENT_DISABLE_DOTENV": "1", "APP_ENV": "dev", "ENTERPRISE_INFRA_ENABLED": "true",
                       "MEMORY_AUTHORIZATION_MODE": "legacy", "AGENT_APP_PASSWORD": self.s["AGENT_APP"],
                       "AGENT_MIGRATOR_PASSWORD": self.s["AGENT_MIGRATOR"], "JAVA_BASE_URL": f"http://127.0.0.1:{self.java}",
                       "SILICONFLOW_API_KEY": "stub", "SILICONFLOW_BASE_URL": self.provider.url,
                       "CONTRACT_REVIEW_MODEL_ENABLED": "true", "CONTRACT_REVIEW_BATCH_CHARS": "1000",
                       "CONTRACT_REVIEW_MULTI_AGENT_BUDGET_SECONDS": "20", "CHAT_TIMEOUT_SECONDS": "30", "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8",
                       "NO_PROXY": "127.0.0.1,localhost"}
        self.python = self.start_python()
        live.wait_http(f"http://127.0.0.1:{self.java}/actuator/health", lambda s, b: b.get("status") == "UP", 240)
        self.ready()

    def start_python(self):
        return self.spawn("python", [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(self.py)], PY_DIR, self.py_env)

    def ready(self):
        live.wait_http(f"http://127.0.0.1:{self.py}/api/v1/ready", lambda s, b: b.get("status") == "ready", 90)

    def restart_python(self):
        live.kill_tree(self.python)
        self.python = self.start_python()
        self.ready()

    def sql(self, query, *params):
        return self.db.execute(query, params).fetchall()

    def down(self):
        for proc in self.procs:
            live.kill_tree(proc)
        for name in self.containers:
            self.docker("rm", "-f", "-v", name)


def ok(response):
    assert response.status_code == 200, f"{response.request.url.path} -> {response.status_code} {response.text[:200]}"
    return response.json()["data"]


def account(c):
    password = "It-" + secrets.token_hex(10) + "a1"
    reg = ok(c.post("/api/auth/register", json={"enterpriseName": "协同测试企业", "adminName": "管理员",
                                                "loginName": "owner", "password": password}))
    return reg["tenantCode"], password, live.login(c, reg["tenantCode"], password)


def prepare(c, token, text):
    contract = live.create_contract(c, token)
    file_id = live.upload(c, token, "contract.txt", text.encode(), "text/plain")["id"]
    live.link_file(c, token, contract, file_id)
    assert live.trigger(c, token, contract, file_id)["status"] == 200
    state = live.poll_knowledge(c, token, contract, file_id)["body"]["data"]
    assert state["knowledgeStatus"] == "ready", state
    version = ok(c.post(f"/api/v1/contracts/{contract}/versions", headers=auth(token), json={"fileId": file_id, "changeSummary": "初版"}))
    return contract, file_id, version["versionId"]


def create(c, token, target, mode="multi_agent"):
    body = {"versionId": target[2], **({"reviewMode": mode} if mode else {})}
    return c.post(f"/api/v1/contracts/{target[0]}/reviews", headers=auth(token), json=body)


def run(c, token, approval, action="run"):
    r = c.post(f"/api/v1/approval-tasks/{approval}/{action}", headers=auth(token))
    assert r.status_code == 200, f"{action} -> {r.status_code} {r.text[:200]}"
    return parse_sse(r.text)


def stored(c, token, approval):
    view = ok(c.get(f"/api/v1/approval-tasks/{approval}", headers=auth(token)))
    return view, json.loads(view["reviewResult"])


def scenario(st: Stack, c: httpx.Client, report: dict):
    mp = st.provider
    code, password, owner = account(c)
    _, _, other = account(c)

    def done(name, **info):
        report[name] = {"passed": True, **info}
        print("PASS", name, json.dumps(info, ensure_ascii=False), flush=True)

    flyway = st.sql("select max(installed_rank), (select version from business.flyway_schema_history order by installed_rank desc limit 1) from business.flyway_schema_history")[0][1]
    foreign = prepare(c, other, contract_text(FOREIGN))
    first = prepare(c, owner, contract_text())
    tenant_a = st.sql("select tenant_id::text from business.contract where id=%s", first[0])[0][0]
    tenant_b = st.sql("select tenant_id::text from business.contract where id=%s", foreign[0])[0][0]

    assert create(c, owner, first, "swarm").status_code == 400
    assert create(c, other, first).status_code == 404
    aid = ok(create(c, owner, first))["approvalId"]
    audits = ok(c.get(f"/api/v1/approval-tasks/{aid}/audits", headers=auth(owner)))
    assert json.loads(audits[0]["detail"])["reviewMode"] == "multi_agent"
    assert c.post(f"/api/v1/approval-tasks/{aid}/run", headers=auth(other)).status_code == 404

    # 1. Full collaboration, longer than the 4s legacy Java timeout.
    mp.reset(delay=1.3)
    began = time.monotonic()
    events = run(c, owner, aid)
    elapsed = time.monotonic() - began
    review = review_event(events)
    info = review["collaboration"]
    assert [e["event"] for e in events] == ["run_started", "review_ready", "approval_required"]
    assert info["status"] == "complete" and review["method"] == "model_structured", info["agents"]
    assert elapsed > 4 and info["coverage"]["totalBatches"] > 1
    assert info["evidenceSearch"] == "rag" and mp.embeddings >= 4
    assert info["coordinator"]["overallRiskLevel"] == "high"
    verdicts = {k["checkId"]: k["status"] for k in info["complianceChecks"]}
    assert verdicts == {"payment": "attention", "term": "satisfied", "liability": "satisfied",
                        "dispute": "missing", "confidentiality": "satisfied"}, verdicts
    assert any(r["sources"] == ["risk_identification", "compliance_check"] and r["clause_id"] for r in review["risks"])
    chunks = dict(st.sql("select id::text, content from agent.knowledge_chunk where tenant_id=%s and document_id=%s", tenant_a, review["documentId"]))
    assert all(r["original_text"] in chunks[r["chunk_id"]] for r in review["risks"])
    assert not any(FOREIGN in u for _, u in mp.calls)
    _, saved = stored(c, owner, aid)
    assert saved["collaboration"] == info and saved["_execution"]["state"] == "waiting_for_approval"
    done("collaboration", seconds=round(elapsed, 1), legacyJavaTimeout=4, modelCalls=len(mp.calls), retrievals=mp.embeddings,
         batches=info["coverage"]["totalBatches"], risks=len(review["risks"]), checks=len(info["complianceChecks"]))

    # 2. Restart Python: replay must not call models; inner graph left no checkpoint.
    thread = st.sql("select thread_id::text from business.approval_task where id=%s", aid)[0][0]
    before = st.sql("select count(*), count(*) filter (where checkpoint_ns <> '') from agent.checkpoints where thread_id=%s", f"kq:{tenant_a}:{thread}")[0]
    st.restart_python()
    mp.reset()
    assert review_event(run(c, owner, aid)) == review and not mp.calls
    assert before[0] > 0 and before[1] == 0
    done("replay_after_restart", checkpoints=before[0], innerCheckpoints=before[1])

    # 3. Tenant isolation in API and database roles.
    for method, path, body in (("GET", "", None), ("GET", "/audits", None), ("POST", "/approve", {"version": 0})):
        assert c.request(method, f"/api/v1/approval-tasks/{aid}{path}", headers=auth(other), json=body).status_code == 404
    assert ok(c.get("/api/v1/approval-tasks?status=all", headers=auth(other))) == []
    from psycopg_pool import ConnectionPool
    from psycopg.conninfo import make_conninfo
    from app.agents.contract_review.service import ReviewFlowError
    from app.agents.contract_review.text import SqlContractText
    from app.knowledge.keyword_retrieval import KeywordRetriever

    with st.connect("business_app", "BUSINESS_APP") as db:
        db.execute("select set_config('app.tenant_id', %s, false)", (tenant_b,))
        assert db.execute("select count(*) from business.approval_task where id=%s", (aid,)).fetchone()[0] == 0
        db.execute("select set_config('app.tenant_id', %s, false)", (tenant_a,))
        try:
            db.execute("update business.approval_audit set detail='{}' where approval_id=%s", (aid,))
            raise AssertionError("audit was mutable")
        except psycopg.errors.InsufficientPrivilege:
            pass
    with ConnectionPool(make_conninfo(host="127.0.0.1", port=st.pg, dbname=DB, user="agent_app", password=st.s["AGENT_APP"],
                                      options="-c search_path=agent")) as pool:
        try:
            SqlContractText(pool).load_chunks({"tenant_id": tenant_b, "file_id": first[1]})
            raise AssertionError("cross-tenant read")
        except ReviewFlowError:
            pass
        search = KeywordRetriever(pool)
        assert search.search(UUID(tenant_a), "违约金", document_id=UUID(review["documentId"]))
        assert not search.search(UUID(tenant_b), "违约金", document_id=UUID(review["documentId"]))
    done("tenant_isolation")

    # 4. Approval after restart.
    task = f"/api/v1/approval-tasks/{aid}"
    assert c.post(f"{task}/resume", headers=auth(owner)).status_code >= 400
    assert ok(c.post(f"{task}/approve", headers=auth(owner), json={"version": 0, "reason": "同意"}))["status"] == "approved"
    assert applied_value(run(c, owner, aid, "resume")) == 1
    assert stored(c, owner, aid)[1]["_execution"]["state"] == "completed"
    assert c.post(f"{task}/approve", headers=auth(owner), json={"version": 0}).status_code == 409
    done("approve_multi_agent")

    # 5. One failing specialist, then rejection.
    second = prepare(c, owner, contract_text("二"))
    mp.reset(fail={"risk"})
    bid = ok(create(c, owner, second))["approvalId"]
    review = review_event(run(c, owner, bid))
    states = {a["agent"]: (a["status"], a["errorCode"]) for a in review["collaboration"]["agents"]}
    assert review["collaboration"]["status"] == "partial" and states["risk_identification"] == ("failed", "model_error")
    assert states["clause_analysis"][0] == states["compliance_check"][0] == "succeeded"
    assert review["risks"] and all(r["sources"] == ["compliance_check"] for r in review["risks"])
    center = {i["approvalId"]: i for i in ok(c.get("/api/v1/approval-tasks?status=all", headers=auth(owner)))}
    assert center[bid]["reviewMethod"] == "model_structured_partial" and center[bid]["riskCount"] == len(review["risks"])
    assert center[aid]["reviewConclusion"].startswith("多 Agent")
    assert ok(c.post(f"/api/v1/approval-tasks/{bid}/reject", headers=auth(owner), json={"version": 0, "reason": "需补充"}))["status"] == "rejected"
    assert stored(c, owner, bid)[1]["_execution"]["state"] == "completed"
    done("single_agent_failure_and_reject", agents=states)

    # 6. Real wall-clock budget against a hanging provider (same contract after rejection).
    mp.reset(delay=25)
    cid = ok(create(c, owner, second))["approvalId"]
    began = time.monotonic()
    review = review_event(run(c, owner, cid))
    elapsed = time.monotonic() - began
    assert review["method"] == "keyword_fallback" and review["collaboration"]["agents"][0]["errorCode"] == "timeout"
    assert elapsed < 15
    done("hanging_model_budget", seconds=round(elapsed, 1), errorCode=review["collaboration"]["errorCode"])

    # 7. Legacy single-agent regression.
    third = prepare(c, owner, contract_text("三"))
    mp.reset()
    did = ok(create(c, owner, third, mode=None))["approvalId"]
    review = review_event(run(c, owner, did))
    assert set(mp.roles()) == {"legacy"} and review["method"] == "model_structured" and "collaboration" not in review
    assert review["modelBatchSummary"]["batches"]
    detail = json.loads(ok(c.get(f"/api/v1/approval-tasks/{did}/audits", headers=auth(owner)))[0]["detail"])
    assert "reviewMode" not in detail
    assert ok(c.post(f"/api/v1/approval-tasks/{did}/approve", headers=auth(owner), json={"version": 0}))["status"] == "approved"
    assert applied_value(run(c, owner, did, "resume")) == 1
    fourth = prepare(c, owner, contract_text("四"))
    mp.reset(fail={"legacy"})
    eid = ok(create(c, owner, fourth, mode="single"))["approvalId"]
    review = review_event(run(c, owner, eid))
    assert review["method"] == "keyword_fallback" and "collaboration" not in review
    done("legacy_regression", flyway=flyway)

    # 8. The other tenant's own review sees only its content.
    mp.reset()
    fid = ok(create(c, other, foreign))["approvalId"]
    review = review_event(run(c, other, fid))
    owners = {r[0] for r in st.sql("select tenant_id::text from agent.knowledge_chunk where id = any(%s::uuid[])",
                                   [r["chunk_id"] for r in review["risks"]])}
    assert owners == {tenant_b}
    done("second_tenant_review")
    return code, password, owner


def hold(st, c, code, password, owner):
    st.provider.reset(delay=0.5)
    prepare(c, owner, contract_text("浏览器一"))
    prepare(c, owner, contract_text("浏览器二"))
    web = port()
    st.spawn("vite", ["npm.cmd" if os.name == "nt" else "npm", "run", "dev", "--", "--port", str(web)], ROOT / "frontend",
             {"JAVA_PROXY_TARGET": f"http://127.0.0.1:{st.java}", "VITE_API_BASE_URL": "", "BROWSER": "none"})
    live.wait_http(f"http://127.0.0.1:{web}/", lambda s, b: s == 200, 90)
    print(f"HOLD url=http://127.0.0.1:{web} tenant={code} user=owner password={password}", flush=True)
    deadline = time.monotonic() + 1800
    while not (OUT / "stop").exists() and time.monotonic() < deadline:
        st.provider.fail = {"clause"} if (OUT / "fail").exists() else set()
        time.sleep(1)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--hold", action="store_true")
    args = parser.parse_args()
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True)
    st, report = Stack(), {}
    try:
        st.up()
        with httpx.Client(base_url=f"http://127.0.0.1:{st.java}", timeout=90, trust_env=False) as c:
            code, password, owner = scenario(st, c, report)
            (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")
            if args.hold:
                hold(st, c, code, password, owner)
    finally:
        (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")
        st.down()


if __name__ == "__main__":
    main()
