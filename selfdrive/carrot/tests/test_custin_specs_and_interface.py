#!/usr/bin/env python3
"""
TDD Unit Test for Task 1 & Task 2:
1. HYUNDAI_CUSTIN_1ST_GEN specs in values.py (mass=1754, flags |= SEND_LFA).
2. Dedicated CUSTIN override in interface.py (steerActuatorDelay=0.15, startAccel=1.0).
"""
import os
import re

C3_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../"))

class TestCustinSpecsAndInterface:

    def test_values_mass_and_send_lfa(self):
        """Task 1: Verify values.py sets mass=1754 and binds HyundaiFlags.SEND_LFA"""
        values_path = os.path.join(C3_ROOT, "opendbc_repo", "opendbc", "car", "hyundai", "values.py")
        assert os.path.exists(values_path), f"values.py missing at {values_path}"
        with open(values_path, "r", encoding="utf-8") as f:
            text = f.read()

        start_idx = text.find("HYUNDAI_CUSTIN_1ST_GEN")
        assert start_idx != -1, "Could not find HYUNDAI_CUSTIN_1ST_GEN in values.py"
        end_idx = text.find("HYUNDAI_CASPER", start_idx)
        block = text[start_idx:end_idx]

        # Check mass == 1754
        assert "mass=1754" in block, "HYUNDAI_CUSTIN_1ST_GEN mass MUST be 1754 kg for 2.0T Flagship!"
        # Check SEND_LFA flag
        assert "HyundaiFlags.SEND_LFA" in block, "HYUNDAI_CUSTIN_1ST_GEN flags MUST include SEND_LFA!"

    def test_interface_dedicated_custin_override(self):
        """Task 2: Verify interface.py has dedicated HYUNDAI_CUSTIN_1ST_GEN override"""
        interface_path = os.path.join(C3_ROOT, "opendbc_repo", "opendbc", "car", "hyundai", "interface.py")
        assert os.path.exists(interface_path), f"interface.py missing at {interface_path}"
        with open(interface_path, "r", encoding="utf-8") as f:
            text = f.read()

        # Check for dedicated branch
        assert "candidate == CAR.HYUNDAI_CUSTIN_1ST_GEN" in text, "interface.py MUST contain explicit candidate == CAR.HYUNDAI_CUSTIN_1ST_GEN override branch!"
        assert "ret.steerActuatorDelay = 0.15" in text, "Custin 2.0T MUST set steerActuatorDelay = 0.15 for 3.055m wheelbase lead lag!"

    def test_custin_legacy_can_fingerprint_present(self):
        """HYUNDAI_CUSTIN_1ST_GEN must have FINGERPRINTS entry so skip_fw_query still recognizes it."""
        import ast
        fp_path = os.path.join(C3_ROOT, "opendbc_repo", "opendbc", "car", "hyundai", "fingerprints.py")
        with open(fp_path, encoding="utf-8") as f:
            fp_src = f.read()
        tree = ast.parse(fp_src, filename=fp_path)
        fp_assign = None
        for node in tree.body:
            if isinstance(node, ast.Assign):
                if any(isinstance(t, ast.Name) and t.id == "FINGERPRINTS" for t in node.targets):
                    fp_assign = node
        assert fp_assign is not None, "hyundai/fingerprints.py must define FINGERPRINTS for skip_fw_query fallback"
        src_seg = ast.get_source_segment(fp_src, fp_assign) or ""
        assert "CAR.HYUNDAI_CUSTIN_1ST_GEN" in src_seg
        for addr, length in ((67, 8), (68, 8), (127, 8), (832, 8), (1056, 8), (1157, 4), (1414, 3), (1470, 8)):
            assert f"{addr}: {length}" in src_seg, f"Missing Custin CAN fingerprint entry {addr}: {length}"
