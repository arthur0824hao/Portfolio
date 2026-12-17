"""workmem_pg — resolve THIS host's own Work-memory PostgreSQL route.

mem68464: every cluster owns an independent Work-memory PG; clusters exchange rows only by cold sync.
After the 2026-11-18 planned PG cutover, <IP>:5432 on node-a and node-c forwards to the
node-b:5440 shared PostgreSQL primary (the node-a service retains its historic -node-c-forward name).
For this node's independent Work-memory authority, callers ask this module for its local route.

Resolution (first source that names a host wins; port/user come from the same source):
  1. process env PGHOST / PGPORT / PGUSER
  2. host env file(s): $XDG_CONFIG_HOME/bh/body-env.sh (bh-body-env-bootstrap output), then
     $XDG_CONFIG_HOME/bh/$BH_HOST_ID.sh
  3. cluster config .bh/config/pg-cold-sync.yaml: the cluster whose home_prefix is $HOME -> local_dsn
  4. legacy <IP>:5432 (shared PG default; this node's Work-memory uses local authority)
PGUSER set in the process env always wins over the source's user; with no user anywhere, the
cluster config's local_dsn user (the owner role; node-a has no role named after the OS user).

Per-database route (resolve_db / --db): Work-memory is node-local. The default shared route
SHARED_ROUTE = <IP>:5432 now reaches node-b:5440 on node-a/node-c, the promoted physical PG group.
Its default targets include FraudDetect-experiment, arthur-workbench and experiment-archive-catalog.
ExperimentPipeline-database has a DIFFERENT authority: node-b local PG18:5432 with 340 rows, while
the physical shared group retains the historical 74-row copy renamed
ExperimentPipeline-database-stale74-20261118. EP operations need their explicit node-b-local authority
route, not the default shared path; legacy EP lookup by this generic route fails closed.
Work-memory route and generic PGHOST/PGPORT/PGUSER remain independent from this shared default;
the shared caller may explicitly set BH_SHARED_PGHOST/BH_SHARED_PGPORT/BH_SHARED_PGUSER.

Usage:
    from workmem_pg import connect_kwargs
    conn = psycopg2.connect(**connect_kwargs())                 # dbname Work-memory
    conn = psycopg2.connect(**connect_kwargs(connect_timeout=5))
CLI:
    python3 workmem_pg.py --shell   # export PGHOST=… PGPORT=… [PGUSER=…]
    python3 workmem_pg.py --shell --passfile PATH   # explicit override; ambient PGPASSFILE is ignored
    python3 workmem_pg.py --json
    python3 workmem_pg.py --socket  # /dir/.s.PGSQL.<port> for a socket route, else host:port
    python3 workmem_pg.py --psql-args  # -h HOST -p PORT (word-split into a psql command line)
    python3 workmem_pg.py --db ExperimentPipeline-database --shell   # any mode, per-database route
    conn = psycopg2.connect(**connect_kwargs("arthur-workbench"))    # default shared PG physical primary node-b
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from pathlib import Path
from typing import Any

DBNAME = "Work-memory"
LEGACY = {"host": "<IP>", "port": 5432, "user": None}
SHARED_ROUTE = {"host": "<IP>", "port": 5432, "user": "arthur0824hao"}
_EXPORT = re.compile(r"^\s*export\s+(PGHOST|PGPORT|PGUSER)=(.*?)\s*$")


def _config_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "bh"


def _work_root() -> Path:
    env = os.environ.get("WORK_ROOT")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[3]


def _from_env_file(path: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return found
    for line in lines:
        m = _EXPORT.match(line)
        if not m:
            continue
        try:
            parts = shlex.split(m.group(2))
        except ValueError:
            continue
        if len(parts) == 1 and "$" not in parts[0]:
            found[m.group(1)] = parts[0]
    return found


def _from_cluster_config() -> dict[str, Any] | None:
    try:
        import yaml  # optional: without it this step is skipped
    except ImportError:
        return None
    try:
        cfg = yaml.safe_load((_work_root() / ".bh/config/pg-cold-sync.yaml").read_text(encoding="utf-8"))
    except Exception:
        return None
    home = os.path.realpath(str(Path.home()))
    for cluster in ((cfg or {}).get("clusters") or {}).values():
        if not isinstance(cluster, dict):
            continue
        prefix = cluster.get("home_prefix")
        dsn = cluster.get("local_dsn") or {}
        if prefix and dsn.get("host") and os.path.realpath(str(prefix)) == home:
            return {"host": str(dsn["host"]), "port": dsn.get("port"), "user": dsn.get("user")}
    return None


def resolve() -> dict[str, Any]:
    """Return {host, port, user, source} for this host's Work-memory PG."""
    route: dict[str, Any] | None = None
    if os.environ.get("PGHOST"):
        route = {"host": os.environ["PGHOST"], "port": os.environ.get("PGPORT"),
                 "user": os.environ.get("PGUSER"), "source": "env"}
    if route is None:
        files = [_config_dir() / "body-env.sh"]
        if os.environ.get("BH_HOST_ID"):
            files.append(_config_dir() / f"{os.environ['BH_HOST_ID']}.sh")
        for f in files:
            vals = _from_env_file(f)
            if vals.get("PGHOST"):
                route = {"host": vals["PGHOST"], "port": vals.get("PGPORT"),
                         "user": vals.get("PGUSER"), "source": str(f)}
                break
    if route is None:
        found = _from_cluster_config()
        if found:
            route = {**found, "source": "pg-cold-sync.yaml"}
    if route is None:
        route = {**LEGACY, "source": "legacy-default"}
    route["port"] = int(route.get("port") or 5432)
    route["user"] = os.environ.get("PGUSER") or route.get("user") or None
    if not route["user"]:  # e.g. PGHOST in env but no PGUSER: the cluster's owner role, not the OS user
        route["user"] = (_from_cluster_config() or {}).get("user") or None
    return route


def resolve_db(dbname: str = DBNAME) -> dict[str, Any]:
    """Work-memory -> local resolve(); others -> default shared route (node-b physical PG after cutover)."""
    if dbname == DBNAME:
        return resolve()
    return {
        "host": os.environ.get("BH_SHARED_PGHOST") or SHARED_ROUTE["host"],
        "port": int(os.environ.get("BH_SHARED_PGPORT") or SHARED_ROUTE["port"]),
        "user": os.environ.get("BH_SHARED_PGUSER") or SHARED_ROUTE["user"],
        "source": "shared-route",
    }


def psql_args(dbname: str = DBNAME) -> list[str]:
    """['-h', host, '-p', port, '-U', user, '-d', dbname] for a psql/pg_dump subprocess."""
    r = resolve_db(dbname)
    args = ["-h", r["host"], "-p", str(r["port"])]
    if r["user"]:
        args += ["-U", r["user"]]
    return args + ["-d", dbname]


def connect_kwargs(dbname: str = DBNAME, **extra: Any) -> dict[str, Any]:
    """psycopg2.connect(**kwargs) for dbname's route (resolve_db). extra overrides (e.g. user=, connect_timeout=)."""
    r = resolve_db(dbname)
    kwargs: dict[str, Any] = {"host": r["host"], "port": r["port"], "dbname": dbname}
    if r["user"]:
        kwargs["user"] = r["user"]
    kwargs.update(extra)
    # Match --shell's existing agent credential sink; never load the password.
    # Explicit caller passfile (including None) and libpq's env keep precedence.
    user = kwargs.get("user") or ""
    if "passfile" not in kwargs and not os.environ.get("PGPASSFILE") and user.startswith("agent_"):
        kwargs["passfile"] = os.path.expanduser(f"~/.config/bh/secrets/pg/{user}.pgpass")
    return kwargs


def main(argv: list[str]) -> int:
    dbname = DBNAME
    if "--db" in argv:
        i = argv.index("--db")
        if i + 1 >= len(argv):
            print("workmem_pg: --db needs a database name", file=sys.stderr)
            return 2
        dbname = argv[i + 1]
    r = resolve_db(dbname)
    passfile_override = None
    if "--passfile" in argv:
        i = argv.index("--passfile")
        if i + 1 >= len(argv):
            print("workmem_pg: --passfile needs a path", file=sys.stderr)
            return 2
        passfile_override = os.path.expanduser(argv[i + 1])
    if "--json" in argv:
        print(json.dumps(r))
        return 0
    if "--socket" in argv:  # unix socket path for a socket-dir route, else host:port
        host = r["host"]
        print(f"{host}/.s.PGSQL.{r['port']}" if host.startswith("/") else f"{host}:{r['port']}")
        return 0
    if "--psql-args" in argv:  # "-h HOST -p PORT" for shell callers that keep their own -U/-d
        print(f"-h {shlex.quote(r['host'])} -p {r['port']}")
        return 0
    if "--shell" in argv:
        out = [f"export PGHOST={shlex.quote(r['host'])}", f"export PGPORT={r['port']}"]
        if r["user"]:
            out.append(f"export PGUSER={shlex.quote(r['user'])}")
        pf = passfile_override
        if pf is None and r["user"] and r["user"].startswith("agent_"):
            pf = os.path.expanduser(f"~/.config/bh/secrets/pg/{r['user']}.pgpass")
        out.append(f"export PGPASSFILE={shlex.quote(pf)}" if pf else "unset PGPASSFILE")
        print("\n".join(out))
        return 0
    print(f"{r['host']}:{r['port']} user={r['user'] or '-'} source={r['source']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
