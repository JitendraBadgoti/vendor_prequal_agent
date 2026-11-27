"""Generate six synthetic vendor packets. Every company, number and authority here is invented.

    python generator/make_packets.py
"""
import csv
import json
import shutil
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "vendors"
NOTICE = "SYNTHETIC TEST DOCUMENT. Fictional company and issuer. Not a real certificate."

styles = getSampleStyleSheet()
TITLE = ParagraphStyle("t", parent=styles["Title"], fontSize=15, leading=19, spaceAfter=4)
SUB = ParagraphStyle("s", parent=styles["Normal"], fontSize=9, textColor=colors.HexColor("#555555"), alignment=1)
BODY = ParagraphStyle("b", parent=styles["Normal"], fontSize=10.5, leading=16, spaceAfter=3)
HEAD = ParagraphStyle("h", parent=styles["Heading3"], fontSize=11.5, spaceBefore=12, spaceAfter=6)

REQUIREMENTS = {
    "project_name": "Navi Mumbai Hyperscale Data Centre, Phase 1",
    "trade_package": "HV substation and MEP works",
    "currency": "INR",
    "contract_value": 800000000,
    "evaluation_date": "2026-11-27",
    "mobilization_date": "2027-02-01",
    "completion_date": "2028-03-31",
    "license_expiry_warning_days": 60,
    "required_scope_groups": [["high voltage", "high-voltage", "33 kV", "220 kV"], ["MEP"]],
    "accepted_contractor_classes": ["Class A", "Class I"],
    "emr_pass_max": 1.0,
    "emr_fail_above": 1.2,
    "trir_max": 1.0,
    "min_general_liability": 100000000,
    "safety_audit_max_age_days": 365,
    "turnover_multiple": 1.5,
    "required_financial_years": ["FY2023-24", "FY2024-25", "FY2025-26"],
    "min_current_ratio": 1.1,
    "max_revenue_drop_pct": 25,
    "max_debt_to_equity": 2.0,
    "min_solvency_pct_of_contract": 20,
    "solvency_max_age_days": 365,
    "max_arbitration_pct_of_turnover": 10,
    "min_confidence": 0.6,
}

CLEAN_LEGAL = {
    "debarment": "The firm has not been debarred or blacklisted by any government department, public sector undertaking or client.",
    "fraud": "No criminal court has passed any judgment of fraud against the firm or its directors.",
    "arbitration": ["The firm declares that there is no ongoing arbitration involving the firm as on the date of this affidavit."],
    "tax": "The firm has no outstanding tax default or undisputed tax dues.",
    "verification": "This affidavit has been sworn before and notarised by Notary Public, Demo District, Registration No. DEMO-118.",
}


def base(name, slug, gstin, cin):
    return dict(
        name=name, slug=slug, gstin=gstin, cin=cin,
        license=dict(no=f"DEMO-EL/A/{slug[:3].upper()}/2417", cls="Class A", until="31 March 2029", status="Active",
                     scope="High voltage electrical works up to 220 kV, substations and integrated MEP services"),
        insurance=dict(name=name, until="30 September 2028", limit="INR 15.00 Crore"),
        safety=dict(emr="0.82", trir="0.45", date="14 August 2026", iso="30 June 2029",
                    stop="No stop-work order has been issued against the organisation in the last 36 months."),
        years={
            "FY2023-24": dict(turnover=168.40, ca=82.10, cl=49.30, debt=38.00, worth=71.50, audit="Audited"),
            "FY2024-25": dict(turnover=187.20, ca=91.60, cl=52.80, debt=36.20, worth=83.90, audit="Audited"),
            "FY2025-26": dict(turnover=214.75, ca=104.30, cl=58.10, debt=34.60, worth=97.40, audit="Audited"),
        },
        solvency=dict(amount="INR 24.00 Crore", date="12 September 2026"),
        legal=dict(CLEAN_LEGAL),
        financial_format="pdf",
    )


def vendors():
    clean = base("Northgrid Electromech Private Limited", "northgrid-electromech",
                 "27AABCN4821K1Z5", "U31900MH2009PTC194821")

    expired = base("Voltline Engineering Private Limited", "voltline-engineering",
                   "27AAECV7306M1Z2", "U45309MH2012PTC237306")
    expired["license"].update(until="31 August 2026", status="Expired")
    expired["safety"].update(emr="0.94", trir="0.71")

    debarred = base("Harbourline Infra Projects Limited", "harbourline-infra",
                    "27AACCH9154P1Z8", "U45200MH2006PLC159154")
    debarred["legal"].update(
        debarment="The firm has been debarred by the Demo State Public Works Department for a period of two years with effect from 15 June 2026.",
        arbitration=["One arbitration claim of INR 9.80 Crore raised by a former client is pending before a sole arbitrator."])
    debarred["safety"].update(emr="1.08")

    flag = base("Sahyadri Power Systems Private Limited", "sahyadri-power",
                "27AAGCS2648R1Z4", "U40108PN2011PTC142648")
    flag["safety"].update(emr="0.71", trir="0.22")
    flag["insurance"].update(until="30 June 2027")
    flag["years"]["FY2025-26"].update(debt=159.00, worth=73.80, ca=96.40, cl=84.50)
    flag["financial_format"] = "csv"

    missing = base("Kestrel MEP Contractors Private Limited", "kestrel-mep",
                   "27AAFCK5093H1Z7", "U45303MH2014PTC255093")
    del missing["years"]["FY2025-26"]

    mismatch = base("Apex MEP Works Pvt. Ltd.", "apex-mep-works",
                    "27AAHCA6712D1Z9", "U45400MH2016PTC286712")
    mismatch["insurance"].update(name="Apex Infra Solutions Private Limited", until="15 January 2027")
    mismatch["safety"].update(emr="1.12", trir="1.34")
    mismatch["legal"].update(
        arbitration=["An arbitration claim of INR 18.50 Crore filed by a developer is ongoing.",
                     "A second arbitration claim of INR 6.25 Crore filed by a subcontractor is ongoing."],
        verification="This is a self-declaration signed by a director and has not been notarised.")
    return [clean, flag, missing, expired, debarred, mismatch]


def _footer(canvas, doc):
    canvas.saveState()
    canvas.setFont("Helvetica", 8)
    canvas.setFillColor(colors.HexColor("#8a1c1c"))
    canvas.drawCentredString(A4[0] / 2, 28, NOTICE)
    canvas.drawRightString(A4[0] - 50, 14, f"Page {doc.page}")
    canvas.restoreState()


def pdf(path: Path, issuer: str, title: str, blocks: list):
    story = [Paragraph(title, TITLE), Paragraph(issuer, SUB), Spacer(1, 18)]
    for block in blocks:
        if block == "PAGE":
            story.append(PageBreak())
        elif block.startswith("# "):
            story.append(Paragraph(block[2:], HEAD))
        else:
            story.append(Paragraph(block.replace("&", "&amp;"), BODY))
    SimpleDocTemplate(str(path), pagesize=A4, leftMargin=50, rightMargin=50, topMargin=54, bottomMargin=54,
                      invariant=1).build(story, onFirstPage=_footer, onLaterPages=_footer)


def write_packet(v: dict):
    folder = OUT / v["slug"]
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    lic, ins, saf, legal = v["license"], v["insurance"], v["safety"], v["legal"]
    pdf(folder / "01_contractor_licence.pdf", "Demo State Electrical Licensing Board (fictional)",
        "Electrical Contractor Licence", [
            f"Name of Contractor: {v['name']}", f"Licence No: {lic['no']}", f"GSTIN: {v['gstin']}",
            f"CIN: {v['cin']}", f"Contractor Class: {lic['cls']}", f"Licence Status: {lic['status']}",
            "Date of Issue: 01 April 2024", f"Valid Until: {lic['until']}",
            f"Scope of Work: {lic['scope']}"])
    pdf(folder / "02_insurance_certificate.pdf", "Demo Assurance Company (fictional insurer)",
        "Certificate of Insurance: Commercial General Liability", [
            f"Name of Insured: {ins['name']}", "Policy Number: DEMO/CGL/2026/00417",
            f"General Liability Limit: {ins['limit']}", "Policy Start Date: 01 October 2026",
            f"Policy Expiry Date: {ins['until']}",
            "Cover applies to bodily injury and property damage arising from contracted works."])
    pdf(folder / "03_safety_audit_report.pdf", "Demo Safety Auditors LLP (fictional)",
        "Annual Safety Audit Report", [
            f"Organisation Audited: {v['name']}", f"Date of Audit: {saf['date']}",
            f"Experience Modification Rate (EMR): {saf['emr']}",
            f"Total Recordable Incident Rate (TRIR): {saf['trir']}",
            f"ISO 45001:2018 Certificate Valid Until: {saf['iso']}",
            "# Enforcement history", saf["stop"]])

    if v["financial_format"] == "csv":
        with open(folder / "04_financial_summary.csv", "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["Financial Summary", NOTICE])
            w.writerow(["Company Name", v["name"]])
            w.writerow(["GSTIN", v["gstin"]])
            for year, y in v["years"].items():
                w.writerow(["Audit Status", year, y["audit"]])
                for label, key in (("Annual Turnover", "turnover"), ("Current Assets", "ca"),
                                   ("Current Liabilities", "cl"), ("Total Debt", "debt"), ("Net Worth", "worth")):
                    w.writerow([label, year, f"INR {y[key]:.2f} Crore"])
    else:
        blocks = [f"Company Name: {v['name']}", f"CIN: {v['cin']}",
                  "Statement of key figures extracted from the annual accounts."]
        for index, (year, y) in enumerate(v["years"].items()):
            if index == 2:
                blocks.append("PAGE")
            blocks += [f"# Financial year {year}", f"Audit Status {year}: {y['audit']}"]
            blocks += [f"{label} {year}: INR {y[key]:.2f} Crore" for label, key in
                       (("Annual Turnover", "turnover"), ("Current Assets", "ca"),
                        ("Current Liabilities", "cl"), ("Total Debt", "debt"), ("Net Worth", "worth"))]
        pdf(folder / "04_financial_statement.pdf", "Demo & Associates, Chartered Accountants (fictional)",
            "Financial Statement Summary", blocks)

    pdf(folder / "05_bank_solvency.pdf", "Demo Cooperative Bank (fictional)", "Bank Solvency Certificate", [
        f"Name of Account Holder: {v['name']}", f"Solvency Amount: {v['solvency']['amount']}",
        f"Date of Issue: {v['solvency']['date']}",
        "Issued on the customer's request for tender pre-qualification."])
    pdf(folder / "06_legal_affidavit.pdf", "Affidavit submitted by the vendor",
        "Legal and Litigation Affidavit", [
            f"Name of Deponent Firm: {v['name']}", f"GSTIN: {v['gstin']}",
            "# 1. Debarment and blacklisting", legal["debarment"],
            "# 2. Criminal proceedings", legal["fraud"],
            "PAGE", "# 3. Arbitration", *legal["arbitration"],
            "# 4. Taxes", legal["tax"], "# 5. Verification", legal["verification"]])


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    for vendor in vendors():
        write_packet(vendor)
        print("wrote", vendor["slug"])
    (ROOT / "data" / "project_requirements.json").write_text(json.dumps(REQUIREMENTS, indent=2) + "\n")


if __name__ == "__main__":
    main()
