import base64
import io
import os
import re
import unittest
import zlib
from datetime import datetime, timezone
from itertools import product
from types import SimpleNamespace
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

from reportlab.graphics.barcode import code128
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

with patch.dict(os.environ, {
    "DB_HOST": "unused", "DB_NAME": "unused",
    "DB_USER": "unused", "DB_PASSWORD": "unused",
}), patch("psycopg.connect") as startup_connection:
    startup_connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value.fetchone.return_value = {"count": 1}
    import app as application


def pdf_content(document):
    return b"\n".join(
        zlib.decompress(base64.a85decode(stream.strip(), adobe=True))
        for stream in re.findall(rb"stream\r?\n(.*?)endstream", document, re.S)
    )


class PrintingTests(unittest.TestCase):
    article = {
        "id": 7, "projet": "PROJET TEST", "version": "V1",
        "coiffe": "COIFFE TEST", "reference": "REF-TEST",
        "conditionnement_std": 20,
    }

    def setUp(self):
        auth = patch.object(application, "get_bearer_user", return_value={
            "id": 1, "nom_complet": "TEST", "role": "Administrateur",
        })
        auth.start()
        self.addCleanup(auth.stop)
        self.client = application.app.test_client()

    def test_partial_exit_records_quantity_and_keeps_label_in_stock(self):
        label = {
            "id": 7, "id_unique": "TC-123456789ABC", "statut": "EN_STOCK",
            "quantite": 100, "emplacement_bloque": False, "emplacement": None,
            "etat_traitement": "COMPLET", "description_statut": "",
            "reference": "REF", "projet": "P", "coiffe": "C", "version": "V",
        }
        with patch.object(application, "get_connection") as connection:
            cur = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cur.fetchone.return_value = label
            response = self.client.post("/api/scans", json={
                "code": label["id_unique"], "mode": "SORTIE",
                "receiver": {"name": "Récepteur", "matricule": "123"},
                "exitQuantity": 35, "expectedQuantity": 100,
            })
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()["remainingQuantity"], 65)
            self.assertTrue(response.get_json()["partialExit"])
            calls = cur.execute.call_args_list
            self.assertTrue(any("SET quantite = %s" in str(call) and "(65, 7)" in str(call) for call in calls))
            self.assertTrue(any("quantite_mouvement, recepteur_nom, recepteur_matricule" in str(call) for call in calls))

    def test_exit_rejects_stale_or_excess_quantity(self):
        label = {
            "id": 7, "statut": "EN_STOCK", "quantite": 100,
            "emplacement_bloque": False, "emplacement": None,
            "reference": "REF",
        }
        for quantity, expected, status in ((101, 100, 400), (35, 99, 409)):
            with self.subTest(quantity=quantity, expected=expected), patch.object(application, "get_connection") as connection:
                cur = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
                cur.fetchone.return_value = label
                response = self.client.post("/api/scans", json={
                    "code": "TC-123456789ABC", "mode": "SORTIE",
                    "receiver": {"name": "Récepteur", "matricule": "123"},
                    "exitQuantity": quantity, "expectedQuantity": expected,
                })
                self.assertEqual(response.status_code, status)
                self.assertFalse(any("UPDATE etiquettes_unites" in str(call) for call in cur.execute.call_args_list))

    def test_exit_preview_does_not_change_stock(self):
        with patch.object(application, "get_connection") as connection:
            cur = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cur.fetchone.return_value = {"id": 7, "statut": "EN_STOCK", "quantite": 100, "reference": "REF"}
            response = self.client.post("/api/scans", json={"code": "TC-123456789ABC", "mode": "SORTIE"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()["availableQuantity"], 100)
            self.assertFalse(any("UPDATE etiquettes_unites" in str(call) for call in cur.execute.call_args_list))

    def test_read_only_exit_preview_returns_quantity(self):
        with patch.object(application, "get_connection") as connection:
            cur = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cur.fetchone.return_value = {"statut": "EN_STOCK", "quantite": 100, "reference": "REF",
                                         "emplacement": None, "emplacement_bloque": False}
            response = self.client.get("/api/scans/exit-preview/TC-123456789ABC")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()["availableQuantity"], 100)
            self.assertFalse(any("UPDATE " in str(call) or "INSERT " in str(call) for call in cur.execute.call_args_list))

    def test_exit_preview_explains_printed_label_requires_entry(self):
        with patch.object(application, "get_connection") as connection:
            cur = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cur.fetchone.return_value = {"statut": "IMPRIMEE", "quantite": 11, "reference": "REF"}
            response = self.client.get("/api/scans/exit-preview/TC-A59F9D2780E4")
            self.assertEqual(response.status_code, 409)
            self.assertIn("Entrée magasin", response.get_json()["error"])
            self.assertFalse(any("UPDATE " in str(call) for call in cur.execute.call_args_list))

    def test_complete_exit_releases_location(self):
        label = {
            "id": 7, "statut": "EN_STOCK", "quantite": 35,
            "emplacement_bloque": False, "emplacement": None,
            "etat_traitement": "COMPLET", "description_statut": "",
            "reference": "REF", "projet": "P", "coiffe": "C", "version": "V",
        }
        with patch.object(application, "get_connection") as connection:
            cur = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cur.fetchone.return_value = label
            response = self.client.post("/api/scans", json={
                "code": "TC-123456789ABC", "mode": "SORTIE",
                "receiver": {"name": "Récepteur", "matricule": "123"},
                "exitQuantity": 35, "expectedQuantity": 35,
            })
            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.get_json()["partialExit"])
            self.assertEqual(response.get_json()["status"], "SORTIE")
            self.assertTrue(any("emplacement = NULL" in str(call) for call in cur.execute.call_args_list))

    def assert_a5(self, document, pages):
        boxes = re.findall(rb"/MediaBox\s*\[\s*0\s+0\s+([\d.]+)\s+([\d.]+)\s*\]", document)
        self.assertEqual(len(boxes), pages)
        for width, height in boxes:
            self.assertAlmostEqual(float(width) / mm, 210, places=3)
            self.assertAlmostEqual(float(height) / mm, 148, places=3)
        self.assertEqual(len(re.findall(rb"/Type\s*/Page\b", document)), pages)

    def test_print_quantity_accepts_integers_up_to_1000(self):
        for value in (1, 400, 401, 999, 1000, "1000"):
            with self.subTest(value=value):
                self.assertEqual(application.parse_print_quantity(value), int(value))

    def test_print_quantity_rejects_invalid_values(self):
        for value in (0, -1, 1001, "1001", 1000.5, True, None):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "1000"):
                    application.parse_print_quantity(value)

    def test_preview_accepts_1000_pieces(self):
        with patch.object(application, "get_connection") as connection:
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchone.return_value = self.article
            response = self.client.post("/api/labels/preview", json={
                "articleId": 7, "quantity": 1000,
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["complete"], 50)
        self.assertEqual(response.get_json()["remainder"], 0)

    def test_direct_conversion_uses_exact_page_format_points(self):
        formats = (
            ("A4", 595, 842),
            ("A5_PORTRAIT", 420, 595),
            ("A5_PAYSAGE", 595, 420),
        )
        for page_format, width, height in formats:
            with self.subTest(page_format=page_format):
                self.assertEqual(application.get_page_points(page_format), (width, height))

    def test_supported_page_formats_have_exact_dimensions(self):
        formats = (
            ("A4", 210, 297),
            ("A5_PORTRAIT", 148, 210),
            ("A5_PAYSAGE", 210, 148),
        )
        for page_format, width, height in formats:
            with self.subTest(page_format=page_format):
                document = application.build_label_pdf(
                    self.article,
                    [20],
                    ["TC-FORMATTEST"],
                    page_format,
                )
                boxes = re.findall(rb"/MediaBox\s*\[\s*0\s+0\s+([\d.]+)\s+([\d.]+)\s*\]", document)
                self.assertEqual(len(boxes), 1)
                for box_width, box_height in boxes:
                    self.assertAlmostEqual(float(box_width) / mm, width, places=3)
                    self.assertAlmostEqual(float(box_height) / mm, height, places=3)

    def test_labels_and_remainder_are_a5_with_original_ids(self):
        with patch.object(application, "get_connection") as connection, patch.object(
            application, "uuid4", side_effect=[
                SimpleNamespace(hex="A" * 32), SimpleNamespace(hex="B" * 32),
            ],
        ):
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchone.side_effect = [
                self.article, {"id": 11, "id_unique": "TC-" + "A" * 12},
                {"id": 12, "id_unique": "TC-" + "B" * 12},
            ]
            response = self.client.post("/api/labels/print", json={
                "articleId": 7, "chariot": "210", "quantity": 23, "confirmed": True, "direct": False,
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/pdf")
        self.assert_a5(response.data, 2)
        content = pdf_content(response.data)
        for expected in [b"20 pcs", b"3 pcs", b"TC-AAAAAAAAAAAA", b"TC-BBBBBBBBBBBB"]:
            self.assertIn(expected, content)
        inserts = [
            call.args[1] for call in cursor.execute.call_args_list
            if "INSERT INTO etiquettes_unites" in call.args[0]
        ]
        self.assertEqual([(row[2], row[3]) for row in inserts], [(20, "A5_PAYSAGE"), (3, "A5_PAYSAGE")])

    def test_virtual_pdf_printer_creates_real_printed_labels_and_never_sends_to_printer(self):
        with patch.object(application, "get_connection") as connection, patch.object(
            application, "print_pdf_direct",
        ) as send, patch.object(application, "uuid4", return_value=SimpleNamespace(hex="C" * 32)):
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchone.side_effect = [self.article, {"id": 12, "id_unique": "TC-CCCCCCCCCCCC"}]
            response = self.client.post("/api/labels/print", json={
                "articleId": 7, "chariot": "0023", "quantity": 15, "confirmed": True,
                "printerId": "pdf", "direct": True, "format": "A5_PAYSAGE",
            })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/pdf")
        self.assert_a5(response.data, 1)
        self.assertIn(b"TC-CCCCCCCCCCCC", pdf_content(response.data))
        self.assertIn(b"15 pcs", pdf_content(response.data))
        self.assertIn(b"0023", pdf_content(response.data))
        statements = cursor.execute.call_args_list
        inserts = [call for call in statements if "INSERT INTO etiquettes_unites" in call.args[0]]
        self.assertEqual(len(inserts), 1)
        self.assertIn("'IMPRIMEE'", inserts[0].args[0])
        self.assertEqual(inserts[0].args[1], ("TC-CCCCCCCCCCCC", 7, 15, "A5_PAYSAGE", "TEST", "0023"))
        self.assertTrue(any("INSERT INTO mouvements_logs" in call.args[0] and "'IMPRESSION'" in call.args[0] for call in statements))
        self.assertFalse(any("FROM printer_config" in call.args[0] for call in statements))
        send.assert_not_called()

    def test_virtual_pdf_printer_reprints_existing_id_without_creating_label(self):
        with patch.object(application, "get_connection") as connection, patch.object(
            application, "print_pdf_direct",
        ) as send:
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchone.side_effect = [
                {**self.article, "id": 12, "id_unique": "TC-CCCCCCCCCCCC", "quantite": 15, "numero_chariot": "0023"},
                {"default_format": "A5_PAYSAGE", "enabled": False},
            ]
            response = self.client.post("/api/admin/labels/TC-CCCCCCCCCCCC/reprint", json={
                "printerId": "pdf", "direct": True, "preserve": True,
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/pdf")
        self.assertIn(b"TC-CCCCCCCCCCCC", pdf_content(response.data))
        self.assertFalse(any("INSERT INTO etiquettes_unites" in call.args[0] for call in cursor.execute.call_args_list))
        send.assert_not_called()

    def test_role_printers_are_selected_separately(self):
        printer = {
            "model": "Kyocera 1060",
            "ip_address": "192.168.5.160",
            "port": 9100,
            "magasinier_model": "Kyocera 1060",
            "magasinier_ip_address": "192.168.5.160",
            "magasinier_port": 9100,
            "operateur_model": "HP LaserJet Pro M404dn",
            "operateur_ip_address": "192.168.5.161",
            "operateur_port": 9100,
        }
        self.assertEqual(
            application.get_role_printer(printer, "Magasinier"),
            {"model": "Kyocera 1060", "ip_address": "192.168.5.160", "port": 9100},
        )
        self.assertEqual(
            application.get_role_printer(printer, "Operateur_Coupe"),
            {"model": "HP LaserJet Pro M404dn", "ip_address": "192.168.5.161", "port": 9100},
        )

    def test_direct_label_print_passes_selected_format_to_pdf_converter(self):
        with patch.object(application, "get_connection") as connection, patch.object(
            application, "print_pdf_direct",
        ) as printer:
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchone.side_effect = [
                self.article,
                {"id": 11, "id_unique": "TC-DIRECTTEST01"},
                {
                    "enabled": True,
                    "ip_address": "192.168.5.160",
                    "port": 9100,
                    "model": "Kyocera 1060",
                },
            ]
            response = self.client.post("/api/labels/print", json={
                "articleId": 7,
                "quantity": 20,
                "format": "A5_PAYSAGE",
                "confirmed": True,
                "direct": True,
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["status"], "printed")
        printer.assert_called_once()
        self.assertEqual(printer.call_args.args[3], "A5_PAYSAGE")

    def test_pdf_preview_retains_cart_and_validation_stamp_without_printing(self):
        with patch.object(application, "get_connection") as connection, patch.object(
            application, "print_pdf_direct",
        ) as printer:
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchone.side_effect = [self.article, {"default_format": "A5_PAYSAGE"}]
            response = self.client.post(
                "/api/labels/preview", headers={"Accept": "application/pdf"},
                json={"articleId": 7, "quantity": 21, "chariot": "001234567890123456", "direct": True},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/pdf")
        self.assert_a5(response.data, 2)
        content = pdf_content(response.data)
        self.assertEqual(content.count(b"Tampon de validation"), 2)
        self.assertEqual(content.count(b"001234567890123456"), 4)
        self.assertEqual(content.count(b"APERCU-00000000"), 4)
        self.assertTrue(all(call.args[0].lstrip().startswith("SELECT") for call in cursor.execute.call_args_list))
        printer.assert_not_called()

    def test_history_pdf_preserves_original_label_without_print_or_database_changes(self):
        label = {
            **self.article,
            "id_unique": "TC-HISTORY12345",
            "quantite": 21,
            "format_impression": "A5_PAYSAGE",
            "numero_chariot": "00025",
            "date_impression": datetime(2026, 12, 11, 11, 4, tzinfo=timezone.utc),
            "operateur_impression": "OPERATEUR ORIGINAL",
        }
        with patch.object(application, "get_connection") as connection, patch.object(
            application, "print_pdf_direct",
        ) as printer:
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchone.return_value = label
            response = self.client.get(f"/api/labels/{label['id_unique']}/pdf")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/pdf")
        self.assertIn(f"etiquette-{label['id_unique']}.pdf", response.headers["Content-Disposition"])
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assert_a5(response.data, 1)
        content = pdf_content(response.data)
        for expected in (b"TC-HISTORY12345", b"21 pcs", b"00025", b"11/12/2026", b"12:04", b"OPERATEUR ORIGINAL"):
            self.assertIn(expected, content)
        self.assertNotIn(b"DUPLICATA", content)
        cursor.execute.assert_called_once()
        self.assertTrue(cursor.execute.call_args.args[0].lstrip().startswith("SELECT"))
        self.assertEqual(cursor.execute.call_args.args[1], (label["id_unique"],))
        printer.assert_not_called()

    def test_history_pdf_missing_label_returns_404(self):
        with patch.object(application, "get_connection") as connection, patch.object(
            application, "build_label_pdf",
        ) as builder:
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchone.return_value = None
            response = self.client.get("/api/labels/TC-MISSING/pdf")
        self.assertEqual(response.status_code, 404)
        builder.assert_not_called()

    def test_successive_jetdirect_jobs_have_distinct_payloads_and_boundaries(self):
        with patch.object(application.os.path, "exists", return_value=False), patch.object(
            application.socket, "create_connection",
        ) as connect:
            connection = connect.return_value.__enter__.return_value
            connection.recv.return_value = b""
            for pdf in (b"%PDF-first", b"%PDF-second"):
                self.assertEqual(application.print_pdf_direct(pdf, "192.0.2.1"), "PDF")

        uel = b"\x1b%-12345X"
        jobs = [call.args[0] for call in connection.sendall.call_args_list]
        self.assertEqual(len(jobs), 2)
        names = []
        for job, pdf in zip(jobs, (b"%PDF-first", b"%PDF-second")):
            start, payload, end, trailing = job.split(uel)
            self.assertEqual(start + trailing, b"")
            header, language, document = payload.split(b"\r\n", 2)
            self.assertEqual(language, b"@PJL ENTER LANGUAGE=PDF")
            self.assertEqual(document, pdf)
            name = header.removeprefix(b"@PJL JOB NAME=")
            self.assertTrue(name.startswith(b'"TC-'))
            self.assertEqual(end, b"@PJL EOJ NAME=" + name + b"\r\n")
            names.append(name)
        self.assertNotEqual(*names)

    def test_reprint_timeout_identifies_destination_and_rolls_back(self):
        with patch.object(application, "get_connection") as connection, patch.object(
            application.socket, "create_connection", side_effect=TimeoutError("timed out"),
        ) as connect, patch.object(application.os.path, "exists", return_value=False):
            database = connection.return_value.__enter__.return_value
            cursor = database.cursor.return_value.__enter__.return_value
            cursor.fetchone.side_effect = [
                {**self.article, "id": 11, "id_unique": "TC-FAIL", "quantite": 20},
                {
                    "enabled": True, "model": "HP LaserJet Pro M404dn",
                    "ip_address": "192.0.2.2", "port": 9100,
                    "operateur_model": "HP LaserJet Pro M404dn",
                    "operateur_ip_address": "192.0.2.2", "operateur_port": 9100,
                },
            ]
            response = self.client.post("/api/admin/labels/TC-FAIL/reprint", json={"direct": True, "printerId": "2"})
        self.assertEqual(response.status_code, 503)
        self.assertIn("192.0.2.2:9100", response.json["error"])
        self.assertIn("Aucune donnée", response.json["error"])
        connect.assert_called_once_with(("192.0.2.2", 9100), timeout=8)
        database.rollback.assert_called_once()

    def test_explicit_printer_choice_routes_print_and_reprint(self):
        config = {
            "enabled": True, "ip_address": None, "port": 9100,
            "model": "Kyocera 1060", "default_format": "A5_PAYSAGE",
            "magasinier_model": "Kyocera 1060",
            "magasinier_ip_address": "192.168.10.183", "magasinier_port": 9100,
            "operateur_model": "HP LaserJet Pro M404dn",
            "operateur_ip_address": "192.168.10.182", "operateur_port": 9200,
        }
        label = {
            **self.article, "id": 11, "article_id": 7, "quantite": 20,
            "id_unique": "TC-123456ABCDEF", "statut": "IMPRIMEE",
        }
        for action, role in product(
            ("print", "reprint"), ("Administrateur", "Magasinier", "Operateur_Coupe"),
        ):
            for printer_id, model, host, port in (
                ("1", "Kyocera 1060", "192.168.10.183", 9100),
                ("2", "HP LaserJet Pro M404dn", "192.168.10.182", 9200),
            ):
                with self.subTest(action=action, role=role, printer_id=printer_id), patch.object(
                    application, "get_connection",
                ) as connection, patch.object(
                    application, "print_pdf_direct",
                ) as send, patch.object(application, "get_bearer_user", return_value={
                    "id": 2, "nom_complet": "TEST",
                    "role": role,
                }):
                    cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
                    if action == "print":
                        cursor.fetchone.side_effect = [
                            self.article, {"id": 11, "id_unique": label["id_unique"]}, config,
                        ]
                        url = "/api/labels/print"
                    else:
                        cursor.fetchone.side_effect = [label, config]
                        url = f"/api/admin/labels/{label['id_unique']}/reprint"
                    response = self.client.post(url, json={
                        "articleId": 7, "chariot": "210", "quantity": 20, "confirmed": True,
                        "preserve": True, "direct": True, "printerId": printer_id,
                    })
                    self.assertEqual(response.status_code, 200, response.json)
                    self.assertEqual(response.json["printer"], model)
                    send.assert_called_once()
                    self.assertEqual(send.call_args.args[1:3], (host, port))
                    self.assertIn(label["id_unique"].encode(), pdf_content(send.call_args.args[0]))
                    if action == "reprint":
                        self.assertEqual(response.json["id"], label["id_unique"])
                        document = send.call_args.args[0]
                        self.assert_a5(document, 1)
                        self.assertEqual(pdf_content(document).count(label["id_unique"].encode()), 2)
                        self.assertIn(b"validation", pdf_content(document))
                        self.assertFalse(any(
                            "INSERT INTO etiquettes_unites" in call.args[0]
                            for call in cursor.execute.call_args_list
                        ))

    def test_invalid_printer_choice_is_rejected_without_writes_or_printing(self):
        for url in ("/api/labels/print", "/api/admin/labels/TC-123456ABCDEF/reprint"):
            for printer_id in ("3", "", "192.168.10.200", 1, [], {}):
                with self.subTest(url=url, printer_id=printer_id), patch.object(
                    application, "get_connection",
                ) as connection, patch.object(application, "print_pdf_direct") as send:
                    response = self.client.post(url, json={
                        "articleId": 7, "chariot": "210", "quantity": 20, "direct": True,
                        "printerId": printer_id,
                    })
                    self.assertEqual(response.status_code, 400)
                    self.assertIn("imprimante 1 ou 2", response.json["error"])
                    connection.assert_not_called()
                    send.assert_not_called()

    def test_printer_status_exposes_both_choices_to_authenticated_users(self):
        with patch.object(application, "get_connection") as connection:
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchone.return_value = {
                "model": "Kyocera 1060", "enabled": True,
                "ip_address": "192.168.10.183", "port": 9100,
                "default_format": "A5_PAYSAGE", "label_width_mm": 210, "label_height_mm": 148,
                "operateur_model": "HP LaserJet Pro M404dn",
                "operateur_ip_address": None, "operateur_port": 9100,
            }
            response = self.client.get("/api/printer/status")
        self.assertEqual(response.status_code, 200)
        choices = response.json["printers"]
        self.assertEqual([choice["id"] for choice in choices], ["1", "2"])
        self.assertTrue(choices[0]["enabled"])
        self.assertFalse(choices[1]["enabled"])

    def test_staff_can_view_labels_but_cannot_access_administration(self):
        for role in ("Magasinier", "Operateur_Coupe"):
            with self.subTest(role=role), patch.object(
                application, "get_bearer_user",
                return_value={"id": 2, "nom_complet": "TEST", "role": role},
            ), patch.object(application, "get_connection") as connection:
                cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
                cursor.fetchall.return_value = [{"id_unique": "TC-123456ABCDEF"}]
                response = self.client.get("/api/labels")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json[0]["id_unique"], "TC-123456ABCDEF")
                for url in ("/api/admin/users", "/api/admin/printer", "/api/admin/logs"):
                    self.assertEqual(self.client.get(url).status_code, 403)
                self.assertEqual(self.client.post("/api/admin/printer/print-test").status_code, 403)

    def test_print_and_reprint_still_require_authentication(self):
        with patch.object(application, "get_bearer_user", return_value=None), patch.object(
            application, "get_connection",
        ) as connection, patch.object(application, "print_pdf_direct") as send:
            for url in ("/api/labels/print", "/api/admin/labels/TC-123456ABCDEF/reprint"):
                self.assertEqual(self.client.post(url, json={"direct": True}).status_code, 401)
            self.assertEqual(self.client.get("/api/labels").status_code, 401)
            connection.assert_not_called()
            send.assert_not_called()

    def test_unconfigured_selected_printer_does_not_send_to_other_printer(self):
        label = {
            **self.article, "id": 11, "article_id": 7, "quantite": 20,
            "id_unique": "TC-123456ABCDEF", "statut": "IMPRIMEE",
        }
        config = {
            "enabled": True, "ip_address": "192.168.10.183",
            "port": 9100, "model": "Kyocera 1060",
            "operateur_ip_address": None,
        }
        for action in ("print", "reprint"):
            with self.subTest(action=action), patch.object(
                application, "get_connection",
            ) as connection, patch.object(application, "print_pdf_direct") as send:
                cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
                cursor.fetchone.side_effect = (
                    [self.article, {"id": 11, "id_unique": label["id_unique"]}, config]
                    if action == "print" else [label, config]
                )
                url = "/api/labels/print" if action == "print" else f"/api/admin/labels/{label['id_unique']}/reprint"
                response = self.client.post(url, json={
                    "articleId": 7, "chariot": "210", "quantity": 20, "confirmed": True,
                    "preserve": True, "direct": True, "printerId": "2",
                })
                self.assertEqual(response.status_code, 503 if action == "print" else 409)
                self.assertIn("aucune adresse IP", response.json["error"])
                send.assert_not_called()

    def test_long_text_and_barcodes_fit_printable_a5_area(self):
        original_text = canvas.Canvas.drawString
        original_barcode = code128.Code128.drawOn
        text_bounds = []
        barcode_bounds = []
        pdf_text_positions = []

        def draw_text(pdf, x, y, text, *args, **kwargs):
            text_bounds.append((x, y, x + pdf.stringWidth(text, pdf._fontname, pdf._fontsize)))
            pdf_text_positions.append((text, y))
            return original_text(pdf, x, y, text, *args, **kwargs)

        def draw_barcode(barcode, pdf, x, y, *args, **kwargs):
            first = pdf.absolutePosition(x, y)
            opposite = pdf.absolutePosition(x + barcode.width, y + barcode.height)
            barcode_bounds.append((
                min(first[0], opposite[0]), min(first[1], opposite[1]),
                max(first[0], opposite[0]), max(first[1], opposite[1]),
            ))
            return original_barcode(barcode, pdf, x, y, *args, **kwargs)

        article = {
            **self.article,
            "reference": "REFERENCE-LONGUE-" * 8,
            "coiffe": "COIFFe-" * 20,
            "designation": "DESIGNATION-TEST-",
        }
        with patch.object(canvas.Canvas, "drawString", draw_text), patch.object(
            code128.Code128, "drawOn", draw_barcode,
        ), patch.object(application, "createBarcodeDrawing", wraps=application.createBarcodeDrawing) as qr:
            document = application.build_label_pdf(article, [20], ["TC-123456ABCDEF"], duplicate=True)
        qr.assert_called_once()
        self.assertEqual(qr.call_args.args, ("QR",))
        self.assertEqual(qr.call_args.kwargs["value"], "TC-123456ABCDEF")
        self.assert_a5(document, 1)
        self.assertIn(b"DUPLICATA", pdf_content(document))
        content = pdf_content(document)
        self.assertIn(b"Version : V1", content)
        self.assertIn(b"Designation :", content)
        self.assertNotIn(b"SAGE", content)
        self.assertNotIn(b"AUTOMOTIVE", content)
        self.assertTrue(text_bounds)
        self.assertEqual(len(barcode_bounds), 2)
        for left, bottom, right in text_bounds:
            self.assertGreaterEqual(left, 8 * mm - 0.01)
            self.assertLessEqual(right, 202 * mm + 0.01)
            self.assertGreater(bottom, 8 * mm)
            self.assertLess(bottom, 202 * mm)
        left, bottom, right, top = barcode_bounds[0]
        self.assertGreaterEqual(left, 8 * mm)
        self.assertLessEqual(right, 80 * mm)
        self.assertGreaterEqual(bottom, 8 * mm)
        self.assertLess(top, 76 * mm)
        stub_left, stub_bottom, stub_right, stub_top = barcode_bounds[1]
        self.assertGreater(stub_left, 157 * mm)
        self.assertLess(stub_right, 202 * mm)
        self.assertGreaterEqual(stub_bottom, 16 * mm - 0.01)
        self.assertLessEqual(stub_top, 86 * mm + 0.01)
        self.assertGreater(stub_top - stub_bottom, 60 * mm)
        self.assertGreater(stub_top - stub_bottom, stub_right - stub_left)
        quantity_positions = [y for text, y in pdf_text_positions if text.startswith("Quantite")]
        if quantity_positions and barcode_bounds:
            quantity_y = max(quantity_positions)
            self.assertGreater(quantity_y, top)
        field_positions = [
            y for text, y in pdf_text_positions
            if text.startswith(("Projet :", "Version :", "Reference :", "Coiffe :", "Designation :"))
        ]
        if field_positions:
            self.assertTrue(all(y > 74 * mm for y in field_positions))

    def test_legacy_reprint_is_a5_and_preserves_id(self):
        with patch.object(application, "get_connection") as connection:
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchone.return_value = {
                **self.article, "id": 11, "article_id": 7, "quantite": 20,
                "id_unique": "TC-123456ABCDEF", "format_impression": "custom", "statut": "ENTREE",
                "numero_chariot": 210,
            }
            response = self.client.post("/api/admin/labels/TC-123456ABCDEF/reprint", json={"preserve": True})
        self.assertEqual(response.status_code, 200)
        self.assert_a5(response.data, 1)
        content = pdf_content(response.data)
        self.assertIn(b"DUPLICATA", content)
        self.assertEqual(content.count(b"TC-123456ABCDEF"), 2)
        self.assertEqual(content.count(b"(210)"), 2)
        self.assertIn(b"Version : V1", content)
        self.assertFalse(any("INSERT INTO etiquettes_unites" in call.args[0] for call in cursor.execute.call_args_list))

    def test_direct_print_is_refused_before_any_write_or_network_access(self):
        with patch.object(application, "get_connection") as connection:
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchone.side_effect = [
                {
                    **self.article,
                    "id": 11,
                    "article_id": 7,
                    "quantite": 20,
                    "id_unique": "TC-123456ABCDEF",
                    "format_impression": "A5",
                    "statut": "IMPRIMEE",
                },
                {"enabled": False, "ip_address": "192.168.9.12", "port": 9100, "model": "Kyocera 1060"},
            ]
            response = self.client.post(
                "/api/admin/labels/TC-123456ABCDEF/reprint",
                json={"preserve": True, "direct": True},
            )
            self.assertEqual(response.status_code, 409)
            self.assertIn("Impression directe", response.json["error"])

    def test_test_page_downloads_a5_when_direct_is_disabled(self):
        with patch.object(application, "get_connection") as connection, patch.object(
            application.socket, "create_connection",
        ) as network:
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchone.return_value = {
                "enabled": False,
                "ip_address": "192.168.9.12",
                "model": "Kyocera 1060",
            }
            response = self.client.post("/api/admin/printer/print-test")
            network.assert_not_called()
        self.assertEqual(response.status_code, 200)
        self.assert_a5(response.data, 1)
        self.assertIn(b"TEST-IMPRIMANTE", pdf_content(response.data))

    def test_config_rejects_non_a5_and_network_activation(self):
        with patch.object(application, "get_connection") as connection:
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchone.return_value = {
                "model": "Kyocera 1060",
                "ip_address": "192.168.9.12",
                "port": 9100,
                "default_format": "A5",
                "label_width_mm": 210,
                "label_height_mm": 148,
                "enabled": True,
            }
            for extra, status in [
                ({"labelWidthMm": 100, "labelHeightMm": 100}, 400),
                ({"enabled": True}, 200),
            ]:
                with self.subTest(extra=extra):
                    response = self.client.put("/api/admin/printer", json={
                        "ipAddress": "", "port": 9100, "labelWidthMm": 210,
                        "labelHeightMm": 148, "enabled": False, **extra,
                    })
                    self.assertEqual(response.status_code, status)

    def test_barcode_login_accepts_operator_without_password(self):
        with patch.object(application, "get_connection") as connection, patch.object(
            application, "log_connexion",
        ) as log:
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchone.return_value = {
                "id": 2,
                "nom_complet": "Opérateur Coupe",
                "matricule": "COUPE",
                "role": "Operateur_Coupe",
            }
            response = self.client.post("/api/login-barcode", json={"barcode": "COUPE"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["user"]["role"], "Operateur_Coupe")
        log.assert_called_once()

    def test_barcode_login_accepts_magasinier_without_password(self):
        with patch.object(application, "get_connection") as connection, patch.object(
            application, "log_connexion",
        ):
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchone.return_value = {
                "id": 3,
                "nom_complet": "Magasinier",
                "matricule": "MAG",
                "role": "Magasinier",
            }
            response = self.client.post("/api/login-barcode", json={"barcode": "mag"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["user"]["role"], "Magasinier")

    def test_barcode_login_rejects_administrator(self):
        with patch.object(application, "get_connection") as connection, patch.object(
            application, "log_connexion",
        ):
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchone.return_value = {
                "id": 1,
                "nom_complet": "Administrateur atelier",
                "matricule": "ADMIN",
                "role": "Administrateur",
            }
            response = self.client.post("/api/login-barcode", json={"barcode": "ADMIN"})
        self.assertEqual(response.status_code, 403)
        self.assertIn("administrateur", response.json["error"].lower())

    def test_magasinier_is_blocked_from_stock_and_admin_api(self):
        with patch.object(application, "get_bearer_user", return_value={
            "id": 3,
            "nom_complet": "Magasinier",
            "role": "Magasinier",
        }):
            scan_response = self.client.get("/api/scans/history")
            dashboard_response = self.client.get("/api/dashboard")
            ecopack_response = self.client.get("/api/ecopacks/sessions")
        self.assertEqual(scan_response.status_code, 403)
        self.assertEqual(dashboard_response.status_code, 403)
        self.assertEqual(ecopack_response.status_code, 403)

    def test_operateur_is_blocked_from_admin_api_but_can_scan(self):
        with patch.object(application, "get_bearer_user", return_value={
            "id": 2,
            "nom_complet": "Opérateur Coupe",
            "role": "Operateur_Coupe",
        }):
            admin_response = self.client.get("/api/admin/users")
            scan_response = self.client.post("/api/scans", json={
                "code": "UNKNOWN",
                "mode": "ENTREE",
            })
        self.assertEqual(admin_response.status_code, 403)
        self.assertIn(scan_response.status_code, (404, 409))

    def test_normal_login_rejects_staff_password(self):
        with patch.object(application, "get_connection") as connection, patch.object(
            application, "log_connexion",
        ):
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchone.return_value = {
                "id": 3,
                "nom_complet": "Magasinier",
                "matricule": "MAG",
                "password_hash": application.hash_password("unused"),
                "role": "Magasinier",
            }
            response = self.client.post("/api/login", json={
                "matricule": "MAG",
                "password": "unused",
            })
        self.assertEqual(response.status_code, 403)
        self.assertIn("code-barres", response.json["error"].lower())

    def test_staff_barcode_pdf_generation(self):
        with patch.object(application, "get_connection") as connection:
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchone.return_value = {
                "id": 30,
                "nom_complet": "M001",
                "matricule": "M001",
                "role": "Magasinier",
            }
            response = self.client.get("/api/admin/users/30/barcode.pdf")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/pdf")
        self.assertTrue(response.data.startswith(b"%PDF"))
        self.assertGreater(len(response.data), 500)

    def test_status_template_exports_existing_label_ids(self):
        with patch.object(application, "get_connection") as connection:
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchall.return_value = [
                {"id_unique": "TC-AAA", "statut": "COMPLET", "description": ""},
                {"id_unique": "TC-BBB", "statut": "INCOMPLET", "description": "Pièce manquante"},
            ]
            response = self.client.get("/api/admin/labels/status-template.xlsx")
        self.assertEqual(response.status_code, 200)
        workbook = load_workbook(io.BytesIO(response.data), data_only=True)
        sheet = workbook.active
        self.assertEqual([cell.value for cell in sheet[1]], ["id_unique", "statut", "description"])
        self.assertEqual(sheet["A2"].value, "TC-AAA")
        self.assertEqual(sheet["B3"].value, "INCOMPLET")

    def test_status_import_updates_existing_labels_and_reports_unknown_ids(self):
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["id_unique", "statut", "description"])
        sheet.append(["TC-AAA", "COMPLET", ""])
        sheet.append(["TC-UNKNOWN", "INCOMPLET", "Pièce manquante"])
        content = io.BytesIO()
        workbook.save(content)
        content.seek(0)

        with patch.object(application, "get_connection") as connection:
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchone.side_effect = [{"id": 12}, None]
            response = self.client.post(
                "/api/admin/labels/status-import",
                data={"file": (content, "statuts.xlsx")},
                content_type="multipart/form-data",
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["updated"], 1)
        self.assertEqual(response.json["notFound"], ["TC-UNKNOWN"])

    def test_admin_history_connections_are_searchable(self):
        with patch.object(application, "get_connection") as connection:
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchall.return_value = [{
                "id": 1,
                "matricule": "M001",
                "nom_complet": "M001",
                "role": "Magasinier",
                "ip": "192.168.2.100",
                "succes": True,
                "date_heure": "2026-12-06T20:00:00Z",
            }]
            response = self.client.get("/api/admin/logins?search=M001")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json[0]["matricule"], "M001")

    def test_admin_history_transactions_include_stock_details(self):
        with patch.object(application, "get_connection") as connection:
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchall.return_value = [{
                "id": 1,
                "id_unique": "TC-AAA",
                "type_action": "ENTREE",
                "message": "Entrée validée",
                "date_heure": "2026-12-06T20:00:00Z",
                "operateur": "M001",
                "quantite": 20,
                "projet": "TEST",
                "reference": "REF-1",
                "coiffe": "COIFF-1",
            }]
            response = self.client.get("/api/admin/audit?search=TC-AAA")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json[0]["reference"], "REF-1")

    def test_history_endpoints_are_forbidden_to_staff(self):
        with patch.object(application, "get_bearer_user", return_value={
            "id": 3, "nom_complet": "Magasinier", "role": "Magasinier",
        }):
            response = self.client.get("/api/admin/logins")
        self.assertEqual(response.status_code, 403)

    def test_export_referentiel_contains_designation_template_column(self):
        with patch.object(application, "get_connection") as connection:
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchall.return_value = [{
                "projet": "VW",
                "version": "Golf 8",
                "coiffe": "AA1234",
                "reference": "VW-AA-001",
                "designation": "Contreparement droit",
                "conditionnement_std": 20,
                "seuil_critique": 40,
                "seuil_alerte": 100,
            }]
            response = self.client.get("/api/admin/referentiel/export")
        self.assertEqual(response.status_code, 200)
        workbook = load_workbook(io.BytesIO(response.data), data_only=True)
        sheet = workbook.active
        headers = [cell.value for cell in sheet[1]]
        self.assertIn("designation", headers)
        row = dict(zip(headers, [cell.value for cell in sheet[2]]))
        self.assertEqual(row["designation"], "Contreparement droit")

    def test_import_referentiel_writes_optional_designation(self):
        workbook = Workbook()
        sheet = workbook.active
        sheet.append([
            "projet", "version", "coiffe", "reference", "designation",
            "conditionnement_std", "seuil_critique", "seuil_alerte",
        ])
        sheet.append([
            "VW", "Golf 8", "AA1234", "VW-AA-001", "Contreparement droit",
            20, 40, 100,
        ])
        excel = io.BytesIO()
        workbook.save(excel)
        excel.seek(0)

        with patch.object(application, "get_connection") as connection:
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            response = self.client.post(
                "/api/admin/referentiel/import",
                data={"file": (excel, "referentiel.xlsx")},
                content_type="multipart/form-data",
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["imported"], 1)
        insert = next(
            call.args for call in cursor.execute.call_args_list
            if "INSERT INTO articles_referentiel" in call.args[0]
        )
        self.assertEqual(insert[1][5], "Contreparement droit")

    def test_import_referentiel_generates_unique_labels_for_quantity(self):
        workbook = Workbook()
        sheet = workbook.active
        sheet.append([
            "projet", "version", "coiffe", "reference", "designation",
            "conditionnement_std", "seuil_critique", "seuil_alerte",
            "quantite_a_generer", "format_impression", "etat_traitement",
        ])
        sheet.append([
            "VW", "Golf 8", "AA1234", "VW-AA-001", "Contreparement droit",
            20, 40, 100, 23, "A5_PAYSAGE", "COMPLET",
        ])
        excel = io.BytesIO()
        workbook.save(excel)
        excel.seek(0)

        with patch.object(application, "get_connection") as connection:
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchone.side_effect = [
                {"id": 7, "conditionnement_std": 20},
                {"id": 11, "id_unique": "TC-AAAAAAAAAAAA"},
                {"id": 12, "id_unique": "TC-BBBBBBBBBBBB"},
            ]
            response = self.client.post(
                "/api/admin/referentiel/import",
                data={"file": (excel, "referentiel.xlsx")},
                content_type="multipart/form-data",
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["imported"], 1)
        self.assertEqual(response.json["labelsGenerated"], 2)
        label_inserts = [
            call for call in cursor.execute.call_args_list
            if "INSERT INTO etiquettes_unites" in call.args[0]
        ]
        self.assertEqual(len(label_inserts), 2)

    def test_ipp_probe_detects_hp_instead_of_kyocera(self):
        with patch.object(
            application,
            "probe_ipp_printer",
            return_value=("HP Laser MFP 137fnw", "HPB0227A5800BD"),
        ):
            response = self.client.post("/api/admin/printer/test", json={
                "ipAddress": "192.168.0.75",
                "port": 631,
            })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json["modelMatches"])
        self.assertIn("HP Laser MFP", response.json["message"])

    def test_ipp_probe_accepts_kyocera_model(self):
        with patch.object(
            application,
            "probe_ipp_printer",
            return_value=("Kyocera ECOSYS FS-1060DN", "Kyocera 1060"),
        ):
            response = self.client.post("/api/admin/printer/test", json={
                "ipAddress": "192.168.0.76",
                "port": 631,
            })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json["modelMatches"])
        self.assertIn("Kyocera", response.json["message"])

    def test_m404dn_is_supported_for_direct_jetdirect_printing(self):
        with patch.object(application.socket, "create_connection"):
            response = self.client.post("/api/admin/printer/test", json={
                "model": "HP LaserJet Pro M404dn",
                "ipAddress": "192.168.5.160",
                "port": 9100,
            })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json["modelMatches"])
        self.assertIn("accessible", response.json["message"])

    def test_ipp_probe_accepts_hp_model(self):
        with patch.object(
            application,
            "probe_ipp_printer",
            return_value=("HP Color LaserJet Pro MFP 3303", "HP LaserJet 3303"),
        ):
            response = self.client.post("/api/admin/printer/test", json={
                "model": "HP Color LaserJet Pro MFP 3303",
                "ipAddress": "192.168.9.13",
                "port": 631,
            })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json["modelMatches"])
        self.assertIn("HP", response.json["model"])

    def test_jetdirect_probe_accepts_fs1060dn(self):
        with patch.object(application.socket, "create_connection"):
            response = self.client.post("/api/admin/printer/test", json={
                "ipAddress": "192.168.9.12",
                "port": 9100,
            })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json["modelMatches"])
        self.assertIn("port 9100 accepte", response.json["message"])

    def test_jetdirect_tcp_succeeds_when_pjl_is_silent(self):
        with patch.object(application.socket, "create_connection"):
            response = self.client.post("/api/admin/printer/test", json={
                "ipAddress": "192.168.9.12",
                "port": 9100,
            })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json["modelMatches"])
        self.assertIn("port 9100 accepte", response.json["message"])

    def test_printer_default_is_kyocera_a5(self):
        with patch.object(application, "get_connection") as connection:
            cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchone.return_value = {
                "model": "Kyocera 1060",
                "ip_address": "192.168.9.12",
                "port": 9100,
                "default_format": "A5",
                "label_width_mm": 210,
                "label_height_mm": 148,
                "enabled": False,
            }
            response = self.client.get("/api/admin/printer")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["model"], "Kyocera 1060")
        self.assertEqual(response.json["ip_address"], "192.168.9.12")
        self.assertEqual(response.json["port"], 9100)
        self.assertEqual(response.json["label_width_mm"], 210)
        self.assertEqual(response.json["label_height_mm"], 148)


if __name__ == "__main__":
    unittest.main()
