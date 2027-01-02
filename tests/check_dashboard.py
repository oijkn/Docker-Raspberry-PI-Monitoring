"""Checks how the dashboard pairs each Raspberry Pi with its cAdvisor. Needs Python 3.9 and Docker.

    python3 tests/check_dashboard.py

The two queries behind the Raspberry Pi menu are read from the dashboard, then run by promtool on invented targets.
A Raspberry Pi must get its own cAdvisor or none: the containers of another one would be worse than an empty panel.
"""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent
DASHBOARD = ROOT / "grafana/provisioning/dashboards/rpi-monitoring.json"
IMAGE = "prom/prometheus:v3.17.0"

# What a target sends. BARE and CPU are a node-exporter without most of its collectors.
UP, DOWN, BARE, CPU, INFO = "up", "down", "bare", "cpu", "info"
NODE, CAD = "node-exporter:9100", "cadvisor:8080"
A_NODE, A_CAD = "192.168.1.11:9100", "192.168.1.11:8080"
B_NODE, B_CAD = "192.168.1.12:9100", "192.168.1.12:8080"


def case(name, nodes, cadvisors, pairs, others=(), job=None, no_uname=(), menu=None):
    """pairs: for a selected Raspberry Pi, the cAdvisor it must get, or None. others: (job, target, state). menu: what it must list."""
    return dict(name=name, nodes=nodes, cadvisors=cadvisors, pairs=pairs, others=others, job=job, no_uname=no_uname, menu=menu)


def own_job(target):
    return "pi-" + target


CASES = [
    # Names
    case("provided names, same address, no cAdvisor", {NODE: UP, A_NODE: UP, B_NODE: UP}, {CAD: UP, A_CAD: UP}, {NODE: CAD, A_NODE: A_CAD, B_NODE: None}),
    case("name with an apostrophe", {"kid's room": UP, "garage": UP}, {"kid's room": UP, "garage": UP}, {"kid's room": "kid's room"}),
    case("readable names", {"attic": UP, "garage": UP}, {"attic": UP, "garage": UP}, {"attic": "attic", "garage": "garage"}),
    case("readable name beside the provided one", {"attic": UP, NODE: UP}, {"attic": UP, CAD: UP}, {"attic": "attic", NODE: CAD}),
    case("an address that starts like another", {"192.168.1.1:9100": UP, A_NODE: UP}, {A_CAD: UP}, {"192.168.1.1:9100": None, A_NODE: A_CAD}),
    case("names that changed during the period", {NODE: UP, "attic": UP}, {CAD: UP, "attic": UP}, {NODE: CAD, "attic": "attic"}),
    case("bookmark of a name that is gone", {"garage": UP}, {"attic": UP}, {"old": None}),
    case("no cAdvisor at all", {NODE: UP}, {}, {NODE: None}),
    # Unrelated names: paired only when there is one of each and nothing unknown
    case("one Raspberry Pi, unrelated names", {"pi.local:9100": UP}, {"dockerstats:8080": UP}, {"pi.local:9100": "dockerstats:8080"}, others=[("prometheus", "localhost:9090", INFO)]),
    case("one Raspberry Pi, unrelated names, known exporter beside", {"pi.local:9100": UP}, {"dockerstats:8080": UP}, {"pi.local:9100": "dockerstats:8080"}, others=[("mysqld_exporter", "db:9104", INFO)]),
    case("one Raspberry Pi, unrelated names, unknown target beside", {"pi.local:9100": UP}, {"dockerstats:8080": UP}, {"pi.local:9100": None}, others=[("x", "db:9104", UP)]),
    case("two Raspberry Pis, one unrelated cAdvisor", {"pi.local:9100": UP, "b:9100": UP}, {"dockerstats:8080": UP}, {"pi.local:9100": None, "b:9100": None}),
    case("one Raspberry Pi, two unrelated cAdvisors", {"pi.local:9100": UP}, {"x:8080": UP, "y:8080": UP}, {"pi.local:9100": None}),
    # Other targets
    case("same address, unrelated target down", {A_NODE: UP}, {A_CAD: UP}, {A_NODE: A_CAD}, others=[("mysql", "192.168.1.11:9104", DOWN)]),
    case("same address, unknown target beside", {A_NODE: UP}, {A_CAD: UP}, {A_NODE: A_CAD}, others=[("x", "192.168.1.11:9617", UP)]),
    case("same address, one job for all, unknown target beside", {A_NODE: UP}, {A_CAD: UP}, {A_NODE: A_CAD}, job=lambda target: "pi", others=[("pi", "192.168.1.11:9617", UP)]),
    case("provided names, unrelated target down", {NODE: UP}, {CAD: UP}, {NODE: CAD}, others=[("mysql", "db:9104", DOWN)]),
    case("provided names, unknown target beside", {NODE: UP}, {CAD: UP}, {NODE: CAD}, others=[("x", "db:9104", UP)]),
    # A Raspberry Pi is down: its cAdvisor must not go to another one
    case("cAdvisor of the other one down", {A_NODE: UP, B_NODE: UP}, {A_CAD: UP, B_CAD: DOWN}, {A_NODE: A_CAD, B_NODE: None}),
    case("other one down, names", {"attic": DOWN, "garage": UP}, {"attic": UP}, {"garage": None}),
    case("other one down, one job for each", {"attic": DOWN, "garage": UP}, {"attic": UP}, {"garage": None}, job=own_job),
    case("other one down, own cAdvisor down", {"attic": DOWN, "garage": UP}, {"attic": UP, "garage": DOWN}, {"garage": None}),
    case("other one down, addresses", {A_NODE: DOWN, B_NODE: UP}, {A_CAD: UP}, {B_NODE: None}),
    case("a Raspberry Pi that is down is not in the menu", {A_NODE: UP, B_NODE: DOWN}, {A_CAD: UP}, {A_NODE: A_CAD}, menu=[A_NODE]),
    # Several Raspberry Pis behind one address
    case("names with a number after a colon", {"pi:1": UP, "pi:2": UP}, {"pi:1": UP, "pi:2": UP}, {"pi:1": "pi:1", "pi:2": "pi:2"}),
    case("names with a number after a colon, second without cAdvisor", {"pi:1": UP, "pi:2": UP}, {"pi:1": UP}, {"pi:1": "pi:1", "pi:2": None}),
    case("shared address", {"gw:9101": UP, "gw:9102": UP}, {"gw:8081": UP, "gw:8082": UP}, {"gw:9101": None, "gw:9102": None}),
    case("shared address, one cAdvisor", {"gw:9101": UP, "gw:9102": UP}, {"gw:8081": UP}, {"gw:9101": None, "gw:9102": None}),
    case("shared address, one of each down", {"gw:9101": DOWN, "gw:9102": UP}, {"gw:8081": UP, "gw:8082": DOWN}, {"gw:9102": None}),
    # IPv6
    case("IPv6 without port", {"fd00::1": UP, "fd00::2": UP}, {"fd00::1": UP, "fd00::2": UP}, {"fd00::1": "fd00::1", "fd00::2": "fd00::2"}),
    case("IPv6, second without cAdvisor", {"fd00::1": UP, "fd00::2": UP}, {"fd00::1": UP}, {"fd00::2": None}),
    case("IPv6, cAdvisor of a machine without node-exporter", {"fd00::2": UP, "x": UP}, {"fd00::1": UP}, {"fd00::2": None}),
    case("IPv6 with port", {"[fd00::1]:9100": UP, "[fd00::2]:9100": UP}, {"[fd00::1]:8080": UP, "[fd00::2]:8080": UP}, {"[fd00::1]:9100": "[fd00::1]:8080", "[fd00::2]:9100": "[fd00::2]:8080"}),
    # node-exporter with few collectors
    case("uname collector disabled", {A_NODE: UP, B_NODE: UP}, {A_CAD: UP, B_CAD: UP}, {A_NODE: A_CAD, B_NODE: B_CAD}, no_uname=[A_NODE], menu=[A_NODE, B_NODE]),
    case("bare node-exporter beside", {A_NODE: BARE, B_NODE: UP}, {A_CAD: UP}, {B_NODE: None}),
    case("bare node-exporter beside, names", {"attic": BARE, "garage": UP}, {"attic": UP}, {"garage": None}),
    case("bare node-exporter beside, one job for each", {"attic": BARE, "garage": UP}, {"attic": UP}, {"garage": None}, job=own_job),
    case("node-exporter that sends the CPU only", {A_NODE: CPU, B_NODE: UP}, {A_CAD: UP}, {A_NODE: A_CAD, B_NODE: None}, menu=[A_NODE, B_NODE]),
    case("shared address, one sends the CPU only", {"gw:9101": CPU, "gw:9102": UP}, {"gw:8081": UP}, {"gw:9102": None}),
]


def series(c):
    """The samples Prometheus would hold, one a minute."""
    found = []

    def add(metric, target, job, value, more=""):
        found.append({"series": f'{metric}{{instance="{target}",job="{job}"{more}}}', "values": f"{value}x100"})

    for target, state in c["nodes"].items():
        job = c["job"](target) if c["job"] else "node"
        add("up", target, job, 0 if state == DOWN else 1)
        if state in (BARE, CPU):
            add("go_build_info", target, job, 1)
        if state == CPU:
            add("node_cpu_seconds_total", target, job, "0+50", ',cpu="0",mode="idle"')
        if state == UP:
            add("node_exporter_build_info", target, job, 1)
            add("node_memory_MemTotal_bytes", target, job, 8)
            if target not in c["no_uname"]:
                add("node_uname_info", target, job, 1)
    for target, state in c["cadvisors"].items():
        job = "c" + c["job"](target) if c["job"] else "cadvisor"
        add("up", target, job, 1 if state == UP else 0)
        if state == UP:
            add("container_last_seen", target, job, 4, ',id="/"')
    for job, target, state in c["others"]:
        add("up", target, job, 0 if state == DOWN else 1)
        if state == INFO:
            add(f"{job}_build_info", target, job, 1)
    return found


def variables(dashboard):
    return {v["name"]: v for v in dashboard["templating"]["list"]}


def query(variable):
    return re.fullmatch(r"query_result\((.*)\)", variable["query"]["query"], re.S)[1]


def promtool_tests(menu):
    """One test for each Raspberry Pi of each case, over a short and a long period."""
    tests, kept = [], re.compile(menu["cadvisor"]["regex"].strip("/"))

    def add(name, c, expression, wanted):
        samples = [{"labels": f'{{instance="{target}"}}', "value": 1} for target in wanted]
        if any(kept.findall(sample["labels"]) != [target] for sample, target in zip(samples, wanted)):
            sys.exit(f"{name}: the regex of the menu does not give the name back")
        tests.append({"name": name, "interval": "1m", "input_series": series(c), "promql_expr_test": [
            {"expr": f"#CASE {name}#\ngroup by (instance) ({expression})".replace("$__range", period), "eval_time": at, "exp_samples": samples}
            for period, at in (("5m", "10m"), ("3h", "70m"))]})

    for c in CASES:
        for selected, cadvisor in c["pairs"].items():
            add(f"{c['name']} [{selected}]", c, query(menu["cadvisor"]).replace("${node:raw}", selected), [cadvisor] if cadvisor else [])
        if c["menu"]:
            add(f"{c['name']} [menu]", c, query(menu["node"]), c["menu"])
    return tests


def unfiltered(panels):
    """Every node or container metric of a panel that does not name the selected Raspberry Pi."""
    for panel in panels:
        for target in panel.get("targets", []):
            for metric, kind, labels in re.findall(r"\b((node|container)_\w+)\s*(\{(?:\$\{\w+:raw\}|[^}])*\})?", target.get("expr", "")):
                wanted = "${node:raw}" if kind == "node" else "${cadvisor:raw}"
                if f'instance="{wanted}"' not in labels:
                    yield f"{panel['title']}, query {target['refId']}: {metric} shows every Raspberry Pi at once"
        yield from unfiltered(panel.get("panels", []))


def main():
    text = DASHBOARD.read_text(encoding="utf-8")
    dashboard = json.loads(text)
    problems = list(unfiltered(dashboard["panels"]))
    # Grafana escapes $node in a query, so a name with a dot or an apostrophe would match nothing. :raw is needed.
    problems += [f"{name} is used without :raw" for name in sorted(set(re.findall(r"\$(?:node|cadvisor)\b|\$\{(?:node|cadvisor)(?!:raw\})[^}]*\}", text)))]

    tests = promtool_tests(variables(dashboard))
    with tempfile.TemporaryDirectory() as folder:
        Path(folder).chmod(0o755)
        Path(folder, "tests.yml").write_text(json.dumps({"tests": tests}), encoding="utf-8")
        done = subprocess.run(["docker", "run", "--rm", "-v", f"{folder}:/work:ro", "--entrypoint", "promtool", IMAGE, "test", "rules", "/work/tests.yml"],
                              capture_output=True, text=True)
    output = done.stdout + done.stderr
    failed = list(dict.fromkeys(re.findall(r"#CASE (.*?)#", output)))
    if "SUCCESS" not in output and not failed:
        sys.exit("promtool did not run:\n" + output[:3000])
    problems += [f"wrong cAdvisor or menu: {name}" for name in failed]

    print(f"{len(tests)} pairing checks, {len(failed)} failed")
    print("\n".join(problems) or "Every panel names the selected Raspberry Pi")
    if failed and "-v" in sys.argv:
        print(output)
    return 1 if problems or done.returncode else 0


if __name__ == "__main__":
    sys.exit(main())
