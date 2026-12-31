"""Code Inspector : failles par motifs, score, formes du graphe et tableau de bord."""

from __future__ import annotations

import importlib
import sys
import types
from pathlib import Path

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

PLUGIN = Path(__file__).resolve().parent.parent / "marketplace" / "plugins" / "code-inspector"


@pytest.fixture(scope="module")
def mod():
    name = "ci_health"
    package = types.ModuleType(name)
    package.__path__ = [str(PLUGIN)]
    sys.modules[name] = package
    yield lambda module: importlib.import_module(f"{name}.{module}")
    for key in [k for k in sys.modules if k == name or k.startswith(name + ".")]:
        del sys.modules[key]


PROJECT = {
    "app/__init__.py": "",
    "app/util.py": "def helper(x):\n    return x + 1\n",
    "app/main.py": "from app.util import helper\nimport os\n\ndef run(cmd):\n    os.system(cmd)\n    return helper(1)\n",
    "web/a.js": "element.innerHTML = userText;\n",
}


def project(tmp_path: Path) -> Path:
    for rel, text in PROJECT.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("path,text,code", [
    ("a.py", 'password = "hunter2hunter2"', "SEC-SECRET"),
    ("a.py", "subprocess.run(x, shell=True)", "SEC-SHELL"),
    ("a.py", "eval(data)", "SEC-EXEC"),
    ("a.py", "requests.get(u, verify=False)", "SEC-TLS"),
    ("a.py", 'cur.execute(f"select * from t where id={i}")', "SEC-SQL"),
    ("a.js", "el.innerHTML = name", "SEC-XSS"),
    ("a.c", "strcpy(dst, src);", "SEC-CBUF"),
    ("a.sh", "curl https://x.example | sudo sh", "SEC-CURLSH"),
    ("key.txt", "-----BEGIN OPENSSH PRIVATE KEY-----", "SEC-PRIVKEY"),
])
def test_security_patterns(mod, path, text, code):
    assert code in {i.code for i in mod("services.health").scan_text(path, text)}


@pytest.mark.parametrize("path,text", [
    ("a.py", "# eval(data)"), ("a.py", "eval(x)  # nosec"), ("a.py", "model.eval()"), ("a.js", "el.innerHTML = ''"),
    ("a.py", "token = os.environ['TOKEN']"), ("a.md", "strcpy(a, b)"),
])
def test_no_false_alarm_on_common_cases(mod, path, text):
    assert not mod("services.health").scan_text(path, text)


def test_scores_links_impact_and_rescan(mod, tmp_path):
    root = project(tmp_path)
    analysis = mod("core.engine").analyze(root)
    health = mod("services.health").assess(analysis)
    assert ("app/main.py", "app/util.py") in health.links
    assert health.blast_radius("app/util.py") == ["app/main.py"]
    assert health.files["app/main.py"].score < health.files["app/util.py"].score
    assert 0 <= health.score <= 100 and health.grade in "ABCDEF"
    before = health.files["web/a.js"].score
    (root / "web/a.js").write_text("element.textContent = userText;\n")
    health = mod("services.health").rescan(health, [i for i in analysis.issues if i.file != "web/a.js"], "web/a.js")
    assert health.files["web/a.js"].score > before


def test_shapes_cover_every_file(mod):
    shapes = mod("services.shapes")
    names = [f"d{i % 3}/f{i}.py" for i in range(30)]
    for points in (shapes.network(names, [(names[0], names[1])]), shapes.sphere(names), shapes.radial(names)):
        assert set(points) == set(names) and all(abs(v) <= 1.01 for p in points.values() for v in p)
    boxes = shapes.treemap([(n, i + 1) for i, n in enumerate(names)])
    assert set(boxes) == set(names) and sum(w * h for _, _, w, h in boxes.values()) == pytest.approx(4)
    assert shapes.network([], []) == {} and shapes.treemap([]) == {}


def test_dashboard_shows_and_opens_files(mod, tmp_path):
    QApplication.instance() or QApplication([])
    analysis = mod("core.engine").analyze(project(tmp_path))
    ui = mod("ui.dashboard")
    board = ui.Dashboard()
    board.resize(1200, 700)
    board.set_analysis(analysis)
    board.show()
    for theme in ui.THEMES:
        board.theme_box.setCurrentText(theme)
        for index in range(board.shape_box.count()):
            board.shape_box.setCurrentIndex(index)
            graph = board.graph
            assert not graph.grab().isNull()
            target = "app/main.py"
            centre = graph.node(target)[0] if graph.shape != "treemap" else graph.rect_of(target).center()
            graph.angle = 0.6
            QTest.mouseClick(graph, Qt.LeftButton, pos=QPointF(centre).toPoint())
            assert graph.selected
    board.graph.select("app/main.py")
    assert "Rayon d" in board.card.toPlainText() and board.btn_rescan.isEnabled()
    board.find.setText("util")
    assert [board.files.item(i).isHidden() for i in range(board.files.count())].count(False) == 1
    board.btn_rescan.click()
    board.close()


@pytest.mark.parametrize("path,text,rule", [
    ("a.py", "def monNom():\n    pass\n", "py-func"), ("a.py", "class ma_classe:\n    pass\n", "py-class"),
    ("a.py", "try:\n    pass\nexcept:\n    pass\n", "py-except"), ("a.py", "def f(a=[]):\n    pass\n", "py-default"),
    ("a.py", "from x import *\n", "py-star"), ("a.js", "var x = 1", "js-var"), ("a.js", "if (a == b) {}", "js-eq"),
    ("a.ts", "console.log(x)", "js-log"), ("a.rs", "fn monNom() {}", "rs-func"), ("a.rs", "struct mon_type;", "rs-type"),
    ("a.rs", "fn f() { x.unwrap(); }", "rs-unwrap"), ("a.h", "int f();", "c-guard"), ("a.sh", "echo ok", "sh-strict"),
    ("a.html", "<html><img src=x></html>", "html-alt"),
])
def test_conventions_are_reported(mod, path, text, rule):
    assert rule in {r for r, _ in mod("services.conventions").check_text(path, text)}


@pytest.mark.parametrize("path,text", [
    ("a.py", "def snake_case():\n    pass\n\nclass Ok:\n    def mousePressEvent(self, e):\n        pass\n\n"
             "    def visit_Name(self, n):\n        pass\n"),
    ("a.js", "const a = b === c; // var x == y\nconst s = 'var a == b'; if (a == null) {}"),
    ("a.rs", "#[cfg(test)]\nmod t { fn f() { x.unwrap(); } }"), ("a.h", "#pragma once\nint f();"),
])
def test_conventions_accept_the_recommended_forms(mod, path, text):
    assert not mod("services.conventions").check_text(path, text)


def test_conventions_report_and_tab(mod, tmp_path):
    QApplication.instance() or QApplication([])
    (tmp_path / "ok.py").write_text("x = 1\n")
    (tmp_path / "bad.py").write_text("def Bad():\n    pass\n")
    report = mod("services.conventions").check(tmp_path)
    assert report.percent("Python") == 50 and [r.ident for r in report.rules] == ["py-func"]
    assert any("README" in what for what, _ in report.project)
    view = mod("ui.conventions_view").ConventionsView()
    view.set_root(tmp_path)
    assert "snake_case" in view.toPlainText() and "Correction" in view.toPlainText()
