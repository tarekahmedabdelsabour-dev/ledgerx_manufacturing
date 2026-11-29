"""Demo data for the Factory app: stations, a production line, three bills of materials (office furniture from raw materials), raw material
receipts, work orders pushed through the app's own scan API (material issue, start / pause / finish, quality inspection, scrap with a reason,
product receipt) so the Factory dashboard, scans and reports have realistic numbers.

    bench --site mysite.localhost execute ledgerx_manufacturing.demo.run

Run ledgerx.demo.foundation first (company LedgerX Egypt, warehouse Cairo Store - LXE, employees). Take a backup first.
Idempotent: every record is looked up by its natural key; a work order is resumed from where it stopped, never repeated. Every step commits
on its own; failures are logged in Error Log under titles starting 'Demo manufacturing'. Factory Settings is filled only where empty.
Only new records are created: the raw material warehouse is the existing Cairo Store, WIP and finished goods get their own new warehouses.
"""
import frappe
from frappe.utils import add_days, now_datetime, nowdate

from ledgerx.shared import run_each
from ledgerx_manufacturing import api

COMPANY, ABBR, BRANCH = "LedgerX Egypt", "LXE", "Cairo (LXE)"
RAW_WH, WIP_WH, FG_WH = "Cairo Store - LXE", "Cairo Work In Progress - LXE", "Cairo Finished Goods - LXE"
RECEIPT_NOTE = "Demo manufacturing: raw material receipt"
# code, name, uom, cost per uom, opening stock
RAW = [("LXM-STEEL-SHEET", "Steel Sheet 1.5 mm", "Kg", 38, 900), ("LXM-ALU-PROFILE", "Aluminium Profile 40x40", "Meter", 95, 400),
	("LXM-WOOD-BOARD", "MDF Board 18 mm", "Nos", 260, 80), ("LXM-FASTENER", "Fastener Set", "Nos", 4.5, 2500), ("LXM-PAINT", "Powder Coating Paint", "Litre", 120, 60)]
# code, name, selling price, [(raw, qty per unit)]
FG = [("LXM-OFFICE-DESK", "Steel Office Desk", 3200, [("LXM-STEEL-SHEET", 8), ("LXM-WOOD-BOARD", 1), ("LXM-FASTENER", 12), ("LXM-PAINT", 0.5)]),
	("LXM-FILING-CABINET", "Four Drawer Filing Cabinet", 2600, [("LXM-STEEL-SHEET", 14), ("LXM-FASTENER", 20), ("LXM-PAINT", 0.8)]),
	("LXM-ALU-SHELF", "Aluminium Shelf Unit", 1700, [("LXM-ALU-PROFILE", 6), ("LXM-FASTENER", 16), ("LXM-PAINT", 0.3)])]
# station, hourly cost, operation, minutes per unit
STATIONS = [("Cutting Station", 60, "Metal Cutting", 6), ("Welding Station", 85, "Welding", 10), ("Assembly Station", 45, "Assembly", 8), ("Coating Booth", 70, "Powder Coating", 5)]
LINE = "Furniture Line A"
# item, qty, what happens: full = everything done, scrap = last job has scrap + a rejected inspection, paused = first job started then paused, open = only released
WORK_ORDERS = [("LXM-OFFICE-DESK", 10, "full"), ("LXM-FILING-CABINET", 8, "scrap"), ("LXM-ALU-SHELF", 15, "paused"), ("LXM-OFFICE-DESK", 5, "open")]


def _say(msg):
	print(msg)


def _insert(doc):
	return frappe.get_doc(doc).insert(ignore_permissions=True)


def _group(*names):
	return next((n for n in names if frappe.db.exists("Item Group", n)), "All Item Groups")


def _ready(_x):
	if not frappe.db.exists("Company", COMPANY) or not frappe.db.exists("Warehouse", RAW_WH):
		frappe.throw("Company or warehouse missing. Run ledgerx.demo.foundation first.")


def _warehouses(row):
	name, label = row
	if not frappe.db.exists("Warehouse", name):
		_insert({"doctype": "Warehouse", "warehouse_name": label, "company": COMPANY})


def _items(row):
	"""Raw material: (code, name, uom, cost). Finished good: (code, name, price)."""
	code, title = row[0], row[1]
	if frappe.db.exists("Item", code):
		return
	if len(row) == 4:
		d = {"item_group": _group("Raw Material"), "stock_uom": row[2], "valuation_rate": row[3]}
	else:
		d = {"item_group": _group("Products"), "stock_uom": "Nos", "standard_rate": row[2]}
	_insert({"doctype": "Item", "item_code": code, "item_name": title, "is_stock_item": 1, **d})


def _settings(_x):
	s = frappe.get_doc("Factory Settings")
	changed = False
	if not s.company:
		s.company, changed = COMPANY, True
	if not s.default_waste_reason and frappe.db.exists("Waste Reason", "Other"):
		s.default_waste_reason, changed = "Other", True
	if changed:
		s.flags.ignore_mandatory = True
		s.save(ignore_permissions=True)


def _station(row):
	name, rate, op, _mins = row
	if not frappe.db.exists("Workstation", name):
		_insert({"doctype": "Workstation", "workstation_name": name, "hour_rate": rate, "production_capacity": 1,
			"working_hours": [{"start_time": "08:00:00", "end_time": "17:00:00", "enabled": 1}]})
	if not frappe.db.exists("Operation", op):
		_insert({"doctype": "Operation", "__newname": op, "workstation": name})


def _line(_x):
	if frappe.db.exists("Production Line", LINE):
		return
	sup = frappe.db.get_value("Employee", {"company": COMPANY, "branch": BRANCH, "status": "Active"}, "name")
	line = _insert({"doctype": "Production Line", "line_name": LINE, "company": COMPANY, "supervisor": sup, "target_per_hour": 6, "notes": "Demo line: cut, weld, assemble, coat.",
		"stations": [{"workstation": s[0], "sequence": i + 1} for i, s in enumerate(STATIONS)]})
	if frappe.get_meta("Workstation").has_field("lx_production_line"):
		for s in STATIONS:  # only the workstations created by this demo
			if not frappe.db.get_value("Workstation", s[0], "lx_production_line"):
				frappe.db.set_value("Workstation", s[0], "lx_production_line", line.name, update_modified=False)


def _receipt(_x):
	"""One Material Receipt for the opening raw material stock (skipped when it exists)."""
	if frappe.db.exists("Stock Entry", {"remarks": RECEIPT_NOTE, "docstatus": 1}):
		return
	se = _insert({"doctype": "Stock Entry", "stock_entry_type": "Material Receipt", "company": COMPANY, "to_warehouse": RAW_WH, "posting_date": add_days(nowdate(), -3),
		"remarks": RECEIPT_NOTE, "items": [{"item_code": c, "qty": qty, "basic_rate": cost, "t_warehouse": RAW_WH} for c, _n, _u, cost, qty in RAW]})
	se.submit()


def _bom(row):
	code, _title, _price, parts = row
	if frappe.db.exists("BOM", {"item": code, "company": COMPANY, "docstatus": 1, "is_active": 1}):
		return
	uom = frappe.db.get_value("Item", code, "stock_uom")
	bom = _insert({"doctype": "BOM", "item": code, "company": COMPANY, "quantity": 1, "uom": uom, "is_active": 1, "is_default": 1, "with_operations": 1, "transfer_material_against": "Work Order",
		"items": [{"item_code": c, "qty": q, "uom": frappe.db.get_value("Item", c, "stock_uom"), "rate": frappe.db.get_value("Item", c, "valuation_rate") or 0} for c, q in parts],
		"operations": [{"operation": op, "workstation": ws, "time_in_mins": mins, "sequence_id": i + 1, "hour_rate": rate} for i, (ws, rate, op, mins) in enumerate(STATIONS)]})
	bom.submit()


def _quality(jc, status, remark):
	"""An In Process inspection through the app's own call; recorded as a manual inspection with the given result."""
	qi = frappe.get_doc("Quality Inspection", api.quality(jc)["name"])
	if qi.docstatus == 0:
		qi.manual_inspection, qi.status, qi.remarks = 1, status, remark
		qi.save()
		qi.submit()


def _work_order(plan):
	code, qty, mode = plan
	wo = frappe.db.get_value("Work Order", {"production_item": code, "fg_warehouse": FG_WH, "qty": qty, "company": COMPANY, "docstatus": ["<", 2]}, "name")
	if not wo:
		bom = frappe.db.get_value("BOM", {"item": code, "company": COMPANY, "docstatus": 1, "is_active": 1}, "name")
		doc = _insert({"doctype": "Work Order", "production_item": code, "bom_no": bom, "qty": qty, "company": COMPANY, "source_warehouse": RAW_WH, "wip_warehouse": WIP_WH,
			"fg_warehouse": FG_WH, "transfer_material_against": "Work Order", "planned_start_date": now_datetime()})
		doc.submit()
		wo = doc.name
	frappe.db.commit()
	if mode == "open":
		return
	for r in api.work_order(wo)["items"]:  # scan and post the materials still to issue
		left = r["required"] - r["transferred"] - r["scanned"]
		if left > 0:
			api.issue_material(wo, r["item_code"], left)
	if frappe.db.exists("Production Scan", {"work_order": wo, "action": "Material Issued", "stock_entry": ["is", "not set"]}):
		api.post_issue(wo)
	frappe.db.commit()
	emp = frappe.db.get_value("Employee", {"company": COMPANY, "branch": BRANCH, "status": "Active"}, "name")
	cards = frappe.get_all("Job Card", filters={"work_order": wo, "docstatus": 0}, pluck="name", order_by="sequence_id asc, creation asc")
	for n, name in enumerate(cards):
		jc = frappe.get_doc("Job Card", name)
		last = n == len(cards) - 1
		if not jc.time_logs:
			api.start(name, emp)
		if mode == "paused":
			if not jc.is_paused:
				api.pause(name, emp)
			break
		scrap = 1 if (mode == "scrap" and last) else 0
		if n == 0:
			_quality(name, "Accepted", "Demo: dimensions and edges within tolerance.")
		if scrap:
			_quality(name, "Rejected", "Demo: one piece with a coating defect, scrapped.")
		out = api.finish(name, qty=jc.for_quantity - scrap, scrap=scrap, reason="Material Defect" if scrap and frappe.db.exists("Waste Reason", "Material Defect") else None, employee=emp)
		if not out["submitted"]:
			frappe.get_doc("Job Card", name).submit()
		frappe.db.commit()
	if mode in ("full", "scrap") and not frappe.get_all("Job Card", filters={"work_order": wo, "docstatus": 0}):
		produced = frappe.db.get_value("Work Order", wo, "produced_qty") or 0
		good = qty - (1 if mode == "scrap" else 0)
		if produced < good:
			api.receive_product(wo, good - produced)


def run():
	_say("Manufacturing demo data")
	steps = [("Foundation check", _ready, [1]), ("Warehouses", _warehouses, [(WIP_WH, "Cairo Work In Progress"), (FG_WH, "Cairo Finished Goods")]),
		("Raw material items", _items, [r[:4] for r in RAW]), ("Finished goods items", _items, [(c, t, p) for c, t, p, _b in FG]),
		("Factory settings", _settings, [1]), ("Stations and operations", _station, STATIONS), ("Production line", _line, [1]), ("Raw material receipt", _receipt, [1]),
		("Bills of materials", _bom, FG), ("Work orders and production", _work_order, WORK_ORDERS)]
	failed_any = False
	for label, fn, items in steps:
		done, failed = run_each(items, fn, f"Demo manufacturing: {label}")
		failed_any = failed_any or bool(failed)
		_say(f"  {label}: {len(done)} ok, {len(failed)} failed")
		if label == "Foundation check" and failed:
			_say("Stopped: run ledgerx.demo.foundation first.")
			return
	_say("Some steps failed. Open Error Log (titles start with 'Demo manufacturing') and send me the errors." if failed_any else "Done. Open the Factory workspace and the /factory screen.")
