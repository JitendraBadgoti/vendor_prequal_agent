"""The four evaluation pillars. Pure Python: same facts and thresholds, same verdicts."""
import re
from datetime import date

from .extract_offline import classify_clause
from .models import Citation, Document, Fact, PillarEvidence, ProjectRequirements, TimelineItem
from .parsing import (inr, normalise_entity, normalise_id, normalise_year, parse_date, parse_money,
                      parse_ratio, squash)

SEVERITY = {"PASS": 0, "MISSING_EVIDENCE": 1, "FLAG": 2, "FAIL": 3}


def worst(verdicts) -> str:
    return max(verdicts, key=SEVERITY.__getitem__, default="MISSING_EVIDENCE")


def d(value: date) -> str:
    return value.strftime("%d %b %Y")


class Evaluation:
    def __init__(self, facts: list[Fact], documents: list[Document], req: ProjectRequirements, today: date):
        self.facts, self.documents, self.req, self.today = facts, documents, req, today
        self.rows: list[PillarEvidence] = []
        self.timeline: list[TimelineItem] = []

    # -- helpers ---------------------------------------------------------
    def all(self, field: str) -> list[Fact]:
        return [f for f in self.facts if f.field == field]

    def good(self, field: str) -> list[Fact]:
        return [f for f in self.all(field) if f.verified]

    def add(self, cid, pillar, criterion, verdict, rationale, threshold, facts=(), value=None, calculation=""):
        facts = list(facts)
        # A low-confidence or partly unverifiable PASS is not a PASS.
        if verdict == "PASS" and facts:
            if min(f.confidence for f in facts) < self.req.min_confidence:
                verdict, rationale = "FLAG", rationale + " Extraction confidence is low, so a person should confirm it."
        bad = [f for f in facts if not f.verified]
        if bad:
            verdict = "MISSING_EVIDENCE"
            rationale = f"Citation check failed: {bad[0].verification_note} The value is not accepted."
        cites = [Citation(source_file=f.source_file, page_number=f.page_number,
                          verbatim_quote=f.quote, verified=f.verified) for f in facts]
        first = cites[0] if cites else Citation(source_file="", page_number=0, verbatim_quote="", verified=False)
        self.rows.append(PillarEvidence(
            criterion_id=cid, pillar=pillar, criterion=criterion, verdict=verdict, rationale=rationale,
            threshold_required=threshold, extracted_value=None if bad else value, calculation="" if bad else calculation,
            source_file=first.source_file, page_number=first.page_number, verbatim_quote=first.verbatim_quote,
            confidence=min((f.confidence for f in facts if f.verified), default=0.0), citations=cites))

    def missing(self, cid, pillar, criterion, threshold, field, what):
        rejected = self.all(field)
        if rejected:
            self.add(cid, pillar, criterion, "MISSING_EVIDENCE", "", threshold, rejected)
        else:
            self.add(cid, pillar, criterion, "MISSING_EVIDENCE", f"{what} was not found in the packet.", threshold)

    def single(self, field: str, parser):
        """All verified facts for a one-value field: (facts, distinct parsed values, unreadable?)."""
        facts = self.good(field)
        parsed = [parser(f.value_text) for f in facts]
        return facts, sorted({p for p in parsed if p is not None}), any(p is None for p in parsed)

    def measured(self, cid, pillar, criterion, threshold, field, what, parser, judge):
        """Standard check: read one value, hand it to `judge(value) -> (verdict, rationale, shown)`."""
        facts, values, unreadable = self.single(field, parser)
        if not facts:
            return self.missing(cid, pillar, criterion, threshold, field, what)
        if not values:
            return self.add(cid, pillar, criterion, "MISSING_EVIDENCE",
                            f"{what} is stated but could not be read unambiguously.", threshold, facts,
                            facts[0].value_text)
        results = [(judge(v), v) for v in values]
        (verdict, rationale, shown), _ = max(results, key=lambda r: SEVERITY[r[0][0]])
        if len(values) > 1 or unreadable:
            verdict = worst([verdict, "FLAG"])
            rationale = f"Documents give conflicting or unclear values for {what.lower()}. " + rationale
        self.add(cid, pillar, criterion, verdict, rationale, threshold, facts, shown)

    def clause(self, cid, pillar, criterion, threshold, field, what, outcomes: dict):
        facts = self.good(field)
        if not facts:
            return self.missing(cid, pillar, criterion, threshold, field, what)
        results = []
        for f in facts:
            label = f.classification or "unclear"
            verdict, rationale = outcomes.get(label, ("FLAG", "The wording is unclear and needs a legal reading."))
            keyword = classify_clause(field, f.quote)
            # Cross-check: a reassuring model reading that keywords contradict goes to a human.
            if verdict == "PASS" and keyword in {"active", "past", "self_declared"}:
                verdict, rationale = "FLAG", f"The extractor read this as '{label}' but keyword checks read it as '{keyword}'."
            results.append((verdict, rationale, label, f))
        verdict, rationale, label, lead = max(results, key=lambda r: SEVERITY[r[0]])
        ordered = [lead] + [f for f in facts if f is not lead]
        self.add(cid, pillar, criterion, verdict, rationale, threshold, ordered, label.replace("_", " ").capitalize())

    def expiry(self, cid, pillar, criterion, field, what, warn_days=0):
        req = self.req
        threshold = f"Valid through completion, {d(req.completion_date)}"

        def judge(expires: date):
            left = (expires - self.today).days
            if expires < self.today:
                return "FAIL", f"Expired {-left} days ago.", d(expires)
            if expires < req.mobilization_date:
                gap = (req.mobilization_date - expires).days
                return "FLAG", f"Expires {gap} days before mobilization on {d(req.mobilization_date)}.", d(expires)
            if left <= warn_days:
                return "FLAG", f"Expires in {left} days, inside the {warn_days}-day warning window.", d(expires)
            if expires < req.completion_date:
                gap = (req.completion_date - expires).days
                return "FLAG", f"Expires mid-project, {gap} days before completion. Require a renewal commitment.", d(expires)
            return "PASS", f"Covers the full project with {(expires - req.completion_date).days} days to spare.", d(expires)

        facts, values, _ = self.single(field, parse_date)
        if values:
            self.timeline.append(TimelineItem(label=what, expires=values[0], source_file=facts[0].source_file))
        self.measured(cid, pillar, criterion, threshold, field, f"{what} expiry date", parse_date, judge)

    # -- licensing -------------------------------------------------------
    def licensing(self):
        req, p = self.req, "LICENSING"
        self.expiry("license_validity", p, "Licence validity", "license.valid_until", "Contractor licence",
                    req.license_expiry_warning_days)

        def status(text):
            return squash(text).lower()

        def judge_status(value):
            if re.search(r"revoked|suspended|cancel|expired|inactive|not active", value):
                return "FAIL", "The licence is not in good standing.", value
            if re.fullmatch(r"(active|valid|in force|current)\.?", value):
                return "PASS", "Registration is in good standing.", value.capitalize()
            return "FLAG", "The status wording is unfamiliar.", value

        self.measured("license_status", p, "Registration status", "Active, not revoked or suspended",
                      "license.status", "Licence status", status, judge_status)

        if req.required_scope_groups:
            wanted = " and ".join("/".join(g[:2]) for g in req.required_scope_groups)

            def judge_scope(scope: str):
                low = scope.lower()
                absent = [g for g in req.required_scope_groups
                          if not any(re.search(rf"\b{re.escape(t.lower())}\b", low) for t in g)]
                if absent:
                    return "FLAG", f"Scope does not explicitly cover: {', '.join(g[0] for g in absent)}.", scope
                return "PASS", "Scope explicitly covers the project trade.", scope

            self.measured("license_scope", p, "Scope covers project trade", wanted, "license.scope",
                          "Licensed scope", squash, judge_scope)
        if req.accepted_contractor_classes:
            accepted = {c.lower() for c in req.accepted_contractor_classes}
            self.measured("contractor_class", p, "Contractor class", " or ".join(req.accepted_contractor_classes),
                          "license.contractor_class", "Contractor class", squash,
                          lambda c: ("PASS", "Class is accepted for this package.", c) if c.lower() in accepted
                          else ("FLAG", "Class is not on the accepted list.", c))
        self.entity_match()
        self.registration_match()

    def entity_match(self):
        names = [f for f in self.facts if f.field.endswith(".entity_name")]
        threshold = "Same legal entity on every document"
        args = ("entity_match", "LICENSING", "Entity name across documents")
        good = [f for f in names if f.verified]
        reference = next((f for f in good if f.field == "license.entity_name"), None)
        if reference is None:
            return self.missing(*args, threshold, "license.entity_name", "The licensed entity name")
        base = normalise_entity(reference.value_text)
        odd = [f for f in good if normalise_entity(f.value_text) != base]
        covered = {f.source_file for f in good}
        unnamed = [doc.filename for doc in self.documents if doc.doc_type != "unknown" and doc.filename not in covered]
        if odd:
            others = "; ".join(sorted({f"'{f.value_text}' in {f.source_file}" for f in odd}))
            self.add(*args, "FAIL", f"Licence names '{reference.value_text}', but found {others}.", threshold,
                     [reference, *odd], f"{len({normalise_entity(f.value_text) for f in good})} different names")
        elif unnamed or len(covered) < 2:
            self.add(*args, "FLAG", "Names agree where stated, but could not be checked on: "
                     f"{', '.join(unnamed) or 'any second document'}.", threshold, good, reference.value_text)
        else:
            self.add(*args, "PASS", f"{len(covered)} documents name the same entity.", threshold,
                     [reference, *[f for f in good if f is not reference]], reference.value_text)

    def registration_match(self):
        args = ("registration_match", "LICENSING", "GSTIN / CIN across documents")
        threshold = "Well formed and identical everywhere"
        formats = {"gstin": r"\d{2}[A-Z]{5}\d{4}[A-Z][A-Z0-9]Z[A-Z0-9]",
                   "cin": r"[LU]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6}"}
        facts, problems, shown, verdicts = [], [], [], []
        for kind, pattern in formats.items():
            found = [f for f in self.facts if f.field.endswith(f".{kind}") and f.verified]
            if not found:
                continue
            facts += found
            values = sorted({normalise_id(f.value_text) for f in found})
            shown.append(f"{kind.upper()} {values[0]}")
            if len(values) > 1:
                verdicts.append("FAIL")
                problems.append(f"{kind.upper()} differs between documents: {', '.join(values)}.")
            elif not re.fullmatch(pattern, values[0]):
                verdicts.append("FLAG")
                problems.append(f"{kind.upper()} {values[0]} is not in the expected format.")
        if not facts:
            return self.missing(*args, threshold, "license.gstin", "A GSTIN or CIN")
        self.add(*args, worst(verdicts or ["PASS"]),
                 " ".join(problems) or "Registration numbers are consistent. Confirm them on the government portal.",
                 threshold, facts, ", ".join(shown))

    # -- safety and insurance -------------------------------------------
    def safety(self):
        req, p = self.req, "SAFETY"

        def judge_emr(v):
            if v > req.emr_fail_above:
                return "FAIL", f"EMR is above the {req.emr_fail_above:.2f} ceiling.", f"{v:.2f}"
            if v > req.emr_pass_max:
                return "FLAG", f"EMR is between {req.emr_pass_max:.2f} and {req.emr_fail_above:.2f}.", f"{v:.2f}"
            return "PASS", "EMR is at or below the pass mark.", f"{v:.2f}"

        self.measured("emr", p, "Experience Modification Rate",
                      f"Pass ≤ {req.emr_pass_max:.2f}, fail > {req.emr_fail_above:.2f}",
                      "safety.emr", "EMR", parse_ratio, judge_emr)
        self.measured("trir", p, "Total Recordable Incident Rate", f"≤ {req.trir_max:.2f}", "safety.trir", "TRIR",
                      parse_ratio, lambda v: ("PASS", "Within the project limit.", f"{v:.2f}") if v <= req.trir_max
                      else ("FLAG", "Above the project limit.", f"{v:.2f}"))

        def judge_audit(audited):
            age = (self.today - audited).days
            if age < 0:
                return "FLAG", "The audit is dated in the future.", d(audited)
            if age > req.safety_audit_max_age_days:
                return "FLAG", f"Latest audit is {age} days old. No current-year certificate.", d(audited)
            return "PASS", f"Audited {age} days ago.", d(audited)

        self.measured("safety_audit", p, "Current safety audit",
                      f"Dated within {req.safety_audit_max_age_days} days", "safety.audit_date",
                      "A safety audit date", parse_date, judge_audit)
        iso = self.good("safety.iso45001_valid_until")
        if iso:
            self.expiry("iso45001", p, "ISO 45001 certificate", "safety.iso45001_valid_until", "ISO 45001 certificate")
            # An ISO certificate lapse is a review item, not an automatic rejection.
            row = self.rows[-1]
            if row.verdict == "FAIL":
                row.verdict = "FLAG"
        else:
            self.missing("iso45001", p, "ISO 45001 certificate", "Valid certificate",
                         "safety.iso45001_valid_until", "An ISO 45001 certificate")
        self.clause("stop_work", p, "Safety stop-work orders", "No active order", "safety.stop_work",
                    "A stop-work order statement", {
                        "none": ("PASS", "No stop-work order is reported."),
                        "past": ("FLAG", "A past stop-work order is disclosed."),
                        "active": ("FAIL", "A safety stop-work order is active.")})
        self.expiry("insurance_validity", p, "Insurance validity", "insurance.valid_until", "Liability insurance")

        def judge_limit(v):
            if v < req.min_general_liability:
                return "FAIL", f"Cover is {inr(req.min_general_liability - v)} below the project minimum.", inr(v)
            return "PASS", "Cover meets the project minimum.", inr(v)

        self.measured("gl_limit", p, "General liability limit", f"≥ {inr(req.min_general_liability)}",
                      "insurance.gl_limit", "General liability limit", parse_money, judge_limit)

    # -- financial -------------------------------------------------------
    def yearly(self, field: str, cautious=min):
        """{year: (value, facts)} from verified facts, and the set of years with conflicting values.

        On conflict `cautious` picks the figure that is less favourable to the vendor.
        """
        table, clash = {}, set()
        for f in self.good(field):
            year, value = normalise_year(f.period), parse_money(f.value_text)
            if year is None or value is None:
                continue
            if year in table and table[year][0] != value:
                clash.add(year)
                table[year] = (cautious(value, table[year][0]), table[year][1] + [f])
            elif year in table:
                table[year][1].append(f)
            else:
                table[year] = (value, [f])
        return table, clash

    def audit_state(self):
        """{year: (is_audited, fact)}"""
        states = {}
        for f in self.good("financial.audit_status"):
            year = normalise_year(f.period)
            if year:
                text = f.value_text.lower()
                ok = bool(re.search(r"\baudited\b", text)) and not re.search(r"unaudited|provisional|not audited", text)
                if year not in states or not ok:
                    states[year] = (ok, f)
        return states

    def financial(self):
        req, p = self.req, "FINANCIAL"
        years = sorted(req.required_financial_years)
        latest = years[-1]
        turnover, clash = self.yearly("financial.turnover")
        audits = self.audit_state()
        required = req.contract_value * req.turnover_multiple
        label = "Average annual turnover"
        threshold = f"≥ {inr(required)} ({req.turnover_multiple:g}× contract) over {len(years)} years"
        absent = [y for y in years if y not in turnover]
        used = [turnover[y][1][0] for y in years if y in turnover]
        if absent:
            have = ", ".join(f"{y} {inr(turnover[y][0])}" for y in years if y in turnover) or None
            why = f"No turnover figure for {', '.join(absent)}. The average is not estimated."
            if used:
                self.add("turnover", p, label, "MISSING_EVIDENCE", why, threshold, used, have)
            else:
                self.missing("turnover", p, label, threshold, "financial.turnover", "Annual turnover")
        else:
            average = sum(turnover[y][0] for y in years) / len(years)
            calc = f"({' + '.join(inr(turnover[y][0]) for y in years)}) ÷ {len(years)} = {inr(average)}"
            if average < required:
                verdict, why = "FAIL", f"Average turnover is {inr(required - average)} short of the threshold."
            elif clash & set(years):
                verdict, why = "FLAG", "Documents report different turnover for the same year."
            else:
                verdict, why = "PASS", "Turnover meets the project threshold."
            self.add("turnover", p, label, verdict, why, threshold,
                     [f for y in years for f in turnover[y][1]], inr(average), calc)

        # Revenue drop between consecutive years on file
        pairs = [(a, b) for a, b in zip(years, years[1:]) if a in turnover and b in turnover and turnover[a][0] > 0]
        drop_threshold = f"No single-year fall above {req.max_revenue_drop_pct:g}%"
        if pairs:
            drops = [((turnover[a][0] - turnover[b][0]) / turnover[a][0] * 100, a, b) for a, b in pairs]
            drop, a, b = max(drops)
            over = drop > req.max_revenue_drop_pct
            verdict = "FLAG" if over else ("MISSING_EVIDENCE" if len(pairs) < len(years) - 1 else "PASS")
            why = (f"Revenue fell {drop:.1f}% from {a} to {b}." if over else
                   "Some years are missing, so the trend is incomplete." if verdict == "MISSING_EVIDENCE" else
                   "No year-on-year fall beyond the limit.")
            shown = f"{drop:.1f}% fall" if drop > 0 else f"{-drop:.1f}% growth"
            self.add("revenue_trend", p, "Revenue trend", verdict, why, drop_threshold,
                     [turnover[a][1][0], turnover[b][1][0]], shown,
                     f"({inr(turnover[a][0])} − {inr(turnover[b][0])}) ÷ {inr(turnover[a][0])} = {drop:.1f}%")
        else:
            self.missing("revenue_trend", p, "Revenue trend", drop_threshold, "financial.trend",
                         "Turnover for two consecutive years")

        # Balance-sheet ratios use the latest required year only: an older year is never substituted.
        assets, assets_clash = self.yearly("financial.current_assets")
        liabilities, liabilities_clash = self.yearly("financial.current_liabilities", max)
        debt, debt_clash = self.yearly("financial.total_debt", max)
        worth, worth_clash = self.yearly("financial.net_worth")
        clashes = {"net_worth": worth_clash, "current_ratio": assets_clash | liabilities_clash,
                   "debt_equity": debt_clash | worth_clash}

        if latest in worth:
            value, facts = worth[latest]
            verdict = "FAIL" if value < 0 else "PASS"
            why = "Net worth is negative." if value < 0 else "Net worth is positive."
            self.add("net_worth", p, "Net worth", verdict, why, f"Not negative ({latest})", facts, inr(value))
        else:
            older = [y for y in worth if worth[y][0] < 0]
            if older:
                self.add("net_worth", p, "Net worth", "FAIL", f"Net worth was negative in {older[-1]} and "
                         f"{latest} is missing.", f"Not negative ({latest})", worth[older[-1]][1], inr(worth[older[-1]][0]))
            else:
                self.missing("net_worth", p, "Net worth", f"Not negative ({latest})", "financial.net_worth_latest",
                             f"Net worth for {latest}")

        threshold = f"≥ {req.min_current_ratio:.2f} ({latest})"
        if latest in assets and latest in liabilities and liabilities[latest][0] > 0:
            ca, cl = assets[latest][0], liabilities[latest][0]
            ratio = ca / cl
            ok = ratio >= req.min_current_ratio
            self.add("current_ratio", p, "Current ratio", "PASS" if ok else "FLAG",
                     "Liquidity meets the minimum." if ok else "Liquidity is below the minimum.", threshold,
                     assets[latest][1] + liabilities[latest][1], f"{ratio:.2f}",
                     f"{inr(ca)} ÷ {inr(cl)} = {ratio:.2f}")
        else:
            self.missing("current_ratio", p, "Current ratio", threshold, "financial.ratio_inputs",
                         f"Current assets and liabilities for {latest}")

        threshold = f"≤ {req.max_debt_to_equity:.2f} ({latest})"
        if latest in debt and latest in worth and worth[latest][0] > 0:
            total, equity = debt[latest][0], worth[latest][0]
            ratio = total / equity
            ok = ratio <= req.max_debt_to_equity
            self.add("debt_equity", p, "Debt to equity", "PASS" if ok else "FLAG",
                     "Leverage is within the limit." if ok else "Leverage is above the limit.", threshold,
                     debt[latest][1] + worth[latest][1], f"{ratio:.2f}",
                     f"{inr(total)} ÷ {inr(equity)} = {ratio:.2f}")
        else:
            self.missing("debt_equity", p, "Debt to equity", threshold, "financial.leverage_inputs",
                         f"Debt and positive equity for {latest}")

        for row in self.rows:
            if row.verdict == "PASS" and latest in clashes.get(row.criterion_id, ()):
                row.verdict = "FLAG"
                row.rationale = f"Documents report different figures for {latest}. " + row.rationale

        threshold = f"Audited statements for {', '.join(years)}"
        not_stated = [y for y in years if y not in audits]
        provisional = [y for y in years if y in audits and not audits[y][0]]
        cited = [audits[y][1] for y in years if y in audits]
        if provisional:
            cited.sort(key=lambda f: normalise_year(f.period) not in provisional)
            self.add("audit_status", p, "Audited financials", "FLAG",
                     f"Unaudited or provisional figures for {', '.join(provisional)}."
                     + (f" Nothing on file for {', '.join(not_stated)}." if not_stated else ""),
                     threshold, cited, "Provisional")
        elif not_stated:
            why = f"No audited statement for {', '.join(not_stated)}."
            if cited:
                self.add("audit_status", p, "Audited financials", "MISSING_EVIDENCE", why, threshold, cited,
                         f"{len(cited)} of {len(years)} years")
            else:
                self.missing("audit_status", p, "Audited financials", threshold, "financial.audit_status", "Audit status")
        else:
            self.add("audit_status", p, "Audited financials", "PASS", "All required years are audited.",
                     threshold, cited, "Audited")

        needed = req.contract_value * req.min_solvency_pct_of_contract / 100
        threshold = f"≥ {inr(needed)}, issued within {req.solvency_max_age_days} days"
        amounts, values, _ = self.single("solvency.amount", parse_money)
        dates, issued, _ = self.single("solvency.issue_date", parse_date)
        if not values or not issued:
            self.missing("solvency", p, "Bank solvency certificate", threshold,
                         "solvency.amount" if not values else "solvency.issue_date", "A dated solvency certificate")
        else:
            amount, when = min(values), min(issued)
            age = (self.today - when).days
            problems = []
            if amount < needed:
                problems.append("The certified amount is below the minimum.")
            if age > req.solvency_max_age_days or age < 0:
                problems.append(f"The certificate date is outside the accepted window ({age} days old).")
            if len(values) > 1 or len(issued) > 1:
                problems.append("Documents give conflicting values.")
            self.add("solvency", p, "Bank solvency certificate", "FLAG" if problems else "PASS",
                     " ".join(problems) or "Solvency is sufficient and current.", threshold, amounts + dates,
                     f"{inr(amount)}, {d(when)}")

    # -- legal -----------------------------------------------------------
    def legal(self):
        req, p = self.req, "LEGAL"
        self.clause("debarment", p, "Debarment or blacklisting", "No active debarment", "legal.debarment",
                    "A debarment declaration", {
                        "none": ("PASS", "The firm declares no debarment."),
                        "past": ("FLAG", "A past debarment is disclosed."),
                        "active": ("FAIL", "An active government or client debarment is disclosed.")})
        self.clause("fraud", p, "Criminal fraud judgments", "No judgment", "legal.fraud_judgment",
                    "A fraud judgment declaration", {
                        "none": ("PASS", "No criminal fraud judgment is declared."),
                        "past": ("FLAG", "A past fraud matter is disclosed."),
                        "active": ("FAIL", "A criminal fraud judgment is disclosed.")})
        self.arbitration()
        self.clause("tax_default", p, "Tax defaults", "No outstanding default", "legal.tax_default",
                    "A tax default declaration", {
                        "none": ("PASS", "No tax default is declared."),
                        "past": ("FLAG", "A past tax default is disclosed."),
                        "active": ("FLAG", "An outstanding tax default or demand is disclosed.")})
        self.clause("verification", p, "Declaration verification", "Notarised or independently verified",
                    "legal.verification", "A verification statement", {
                        "verified": ("PASS", "The declaration is notarised or verified."),
                        "self_declared": ("FLAG", "This is an unverified self-declaration.")})

    def arbitration(self):
        req = self.req
        args = ("arbitration", "LEGAL", "Ongoing arbitration exposure")
        threshold = f"≤ {req.max_arbitration_pct_of_turnover:g}% of latest annual turnover"
        facts = self.good("legal.arbitration_claim")
        if not facts:
            return self.missing(*args, threshold, "legal.arbitration_claim", "An arbitration statement")
        open_claims = [f for f in facts if f.classification == "ongoing"]
        if not open_claims:
            if all(f.classification in {"none", "closed"} for f in facts):
                return self.add(*args, "PASS", "No ongoing arbitration is declared.", threshold, facts, "None ongoing")
            return self.add(*args, "FLAG", "The arbitration wording is unclear.", threshold, facts, "Unclear")
        amounts = [parse_money(f.value_text) for f in open_claims]
        if any(a is None for a in amounts):
            return self.add(*args, "FLAG", "A claim amount could not be read.", threshold, open_claims, "Unreadable")
        unique = {(squash(f.quote), a): a for f, a in zip(open_claims, amounts)}
        total = sum(unique.values())
        turnover, _ = self.yearly("financial.turnover")
        years = [y for y in sorted(req.required_financial_years) if y in turnover]
        if not years or turnover[years[-1]][0] <= 0:
            return self.add(*args, "MISSING_EVIDENCE", "Claims exist but there is no turnover to compare them with.",
                            threshold, open_claims, inr(total))
        year = years[-1]
        base, base_facts = turnover[year]
        pct = total / base * 100
        over = pct > req.max_arbitration_pct_of_turnover
        stale = year != max(req.required_financial_years)
        verdict = "FLAG" if over else ("MISSING_EVIDENCE" if stale else "PASS")
        why = (f"Open claims equal {pct:.1f}% of {year} turnover." if over else
               f"Latest-year turnover is missing; {year} gives {pct:.1f}%." if stale else
               f"Open claims equal {pct:.1f}% of {year} turnover, within the limit.")
        self.add(*args, verdict, why, threshold, open_claims + base_facts[:1], f"{inr(total)} ({pct:.1f}%)",
                 f"{inr(total)} ÷ {inr(base)} = {pct:.1f}%")

    # -- red-flag sweep --------------------------------------------------
    def adverse_sweep(self) -> list[str]:
        """Adverse wording that no extracted fact accounts for goes to a human."""
        covered = [squash(f.quote) for f in self.facts if f.verified]
        warnings = []
        for doc in self.documents:
            for page in doc.pages:
                for sentence in re.split(r"(?<=\.)\s+(?=[A-Z])", squash(page.text)):
                    hit = re.search(r"debarred|blacklisted|stop[- ]work order|convicted|insolvency proceeding|"
                                    r"licen[cs]e (?:is |has been )?(?:revoked|suspended)", sentence, re.I)
                    negated = re.search(r"\b(no|not|never|neither|nil|none)\b", sentence, re.I)
                    if hit and not negated and not any(c in sentence or sentence in c for c in covered):
                        warnings.append(f"{doc.filename} p.{page.number}: '{hit.group(0)}' appears in text that was "
                                        "not assessed. Read this passage.")
        return warnings

    def run(self) -> list[PillarEvidence]:
        self.licensing()
        self.safety()
        self.financial()
        self.legal()
        return self.rows
