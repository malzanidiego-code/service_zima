import os
import unittest

TEMPLATE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates", "index.html")


class DuplicatePanelUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(TEMPLATE_PATH, "r", encoding="utf-8") as handle:
            cls.html = handle.read()

    def test_scan_state_box_markup_and_styles(self):
        for marker in (
            'id="duplicates-scan-state"',
            'id="duplicates-state-title"',
            'id="duplicates-state-grid"',
            'id="duplicates-state-phase"',
            'id="duplicates-state-folder"',
            'id="duplicates-state-count"',
            'id="duplicates-state-note"',
            "Scansione in corso...",
            "Fase attiva",
            "Cartella analizzata",
            "File elaborati",
            "I risultati completi compariranno qui al termine dell'analisi.",
            "#duplicates-scan-state[hidden] { display:none !important; }",
            ".dup-state-running .dup-state-icon",
            ".dup-state-cancelled .dup-state-icon",
            ".dup-state-error .dup-state-icon",
        ):
            self.assertIn(marker, self.html)

    def test_running_cancelled_error_completed_handling(self):
        for marker in (
            "function duplicateProgressState(data)",
            "function isDuplicateActionRunning(data)",
            "function describeDuplicateFolder(data, progress)",
            "function describeDuplicateProgressCount(data, progress)",
            "function setDuplicateInfoState(kind, data)",
            "function hideDuplicateInfoState()",
            'if (/^(Scansione interrotta|Interruzione)/i.test(progress)) return "cancelled";',
            'if (/^Errore/i.test(progress)) return "error";',
            'setDuplicateInfoState("running", { progress: "Avvio confronto...", path_a: currentDupA, path_b: pathB, scope });',
            'if (isDuplicateActionRunning(data)) return;',
            'setDuplicateInfoState("running", data);',
            'setDuplicateInfoState(stateKind, data);',
            "hideDuplicateInfoState();",
            'if (results) { results.classList.add("idle"); results.innerHTML = ""; }',
            "if (actions) actions.replaceChildren();",
            'if (titleEl) titleEl.textContent = "Scansione interrotta manualmente";',
            'if (titleEl) titleEl.textContent = "Scansione non riuscita";',
            'resultBox.classList.remove("idle");',
            'moveAll.textContent = "Sposta tutto in quarantena";',
            'deleteAll.textContent = "Elimina tutto";',
            'move.textContent = "Sposta in quarantena";',
        ):
            self.assertIn(marker, self.html)
        self.assertNotIn('output.innerText = "Preparazione scansione...";', self.html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
