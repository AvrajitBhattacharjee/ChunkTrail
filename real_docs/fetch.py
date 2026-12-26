"""Download the public documents used for the real-document test.

    python real_docs/fetch.py

The files stay on this computer and are not part of the project. Each
publisher's own terms apply to them.
"""

import hashlib
import json
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).parent
FILES = HERE / "files"
EMA = "https://www.ema.europa.eu/en/documents"
FDA = "https://www.accessdata.fda.gov/drugsatfda_docs"
CT = "https://cdn.clinicaltrials.gov/large-docs"
NIST = "https://tsapps.nist.gov/srmext/certificates"
ICH = "https://database.ich.org/sites/default/files"
WHOPAR = "https://extranet.who.int/prequal/sites/default/files/whopar_files"
EC = "https://health.ec.europa.eu/system/files/2016-11"
WHOPIR = "https://extranet.who.int/prequal/sites/default/files/whopir_files"
SOURCES = {
    "assessment_rezdiffra.pdf": f"{EMA}/assessment-report/rezdiffra-epar-public-assessment-report_en.pdf",
    "assessment_adzynma.pdf": f"{EMA}/assessment-report/adzynma-epar-public-assessment-report_en.pdf",
    "assessment_parsabiv.pdf": f"{EMA}/assessment-report/parsabiv-epar-public-assessment-report_en.pdf",
    "smpc_tabrecta.pdf": f"{EMA}/product-information/tabrecta-epar-product-information_en.pdf",
    "smpc_rezdiffra.pdf": f"{EMA}/product-information/rezdiffra-epar-product-information_en.pdf",
    "smpc_uptravi.pdf": f"{EMA}/product-information/uptravi-epar-product-information_en.pdf",
    "label_journavx.pdf": f"{FDA}/label/2025/219209s000lbl.pdf",
    "label_blujepa.pdf": f"{FDA}/label/2025/218230s000lbl.pdf",
    "label_jardiance.pdf": f"{FDA}/label/2025/204629s063lbl.pdf",
    "label_ocrevus.pdf": f"{FDA}/label/2025/761053s036lbl.pdf",
    "quality_review_219209.pdf": f"{FDA}/nda/2025/219209Orig1s000ChemR.pdf",
    "guideline_ich_q7.pdf": "https://database.ich.org/sites/default/files/Q7%20Guideline.pdf",
    "guideline_ich_e6r3.pdf": "https://database.ich.org/sites/default/files/ICH_E6(R3)_Step4_FinalGuideline_2025_0106.pdf",
    "protocol_nct02558296.pdf": f"{CT}/96/NCT02558296/Prot_SAP_000.pdf",
    "sap_nct04806451.pdf": f"{CT}/51/NCT04806451/SAP_001.pdf",
    "sap_nct04701983.pdf": f"{CT}/83/NCT04701983/SAP_001.pdf",
    "sap_nct04490915.pdf": f"{CT}/15/NCT04490915/SAP_001.pdf",
    "sap_nct05915702.pdf": f"{CT}/02/NCT05915702/SAP_001.pdf",
    "certificate_srm_1950.pdf": f"{NIST}/1950.pdf",
    "certificate_srm_967b.pdf": f"{NIST}/967b.pdf",
    "certificate_srm_914b.pdf": f"{NIST}/914B.pdf",
    "inspection_who_lupin.pdf": f"{WHOPIR}/WHOPIR_Lupin-Nagpur_8-11September2025.pdf",
    "inspection_who_pharmevo.pdf": f"{WHOPIR}/WHOPIR_PharmEvo_11-13September2024.pdf",
    "review_integrated_217785.pdf": f"{FDA}/nda/2024/217785Orig1s000IntegratedR.pdf",
    "review_multidiscipline_217469.pdf": f"{FDA}/nda/2024/217469Orig1s000MultidisciplineR.pdf",
    "review_statistical_217806.pdf": f"{FDA}/nda/2024/217806Orig1s000StatR.pdf",
    "review_name_212849.pdf": f"{FDA}/nda/2024/212849Orig1s000NameR.pdf",
    "review_other_761248.pdf": f"{FDA}/nda/2024/761248Orig1s000OtherR.pdf",
    "orphan_report_4444.pdf": "https://www.ema.europa.eu/system/files/documents/orphan-maintenance-report-post/h-4444-omar_en.pdf",
    "withdrawal_report_nidlegy.pdf": f"{EMA}/withdrawal-report/withdrawal-assessment-report-nidlegy_en.pdf",
    "guide_ema_publishing.pdf": f"{EMA}/other/guide-information-human-medicines-evaluated-european-medicines-agency-what-agency-publishes-when_en.pdf",
    "referral_amoxil.pdf": f"{EMA}/referral/amoxil-article-30-referral-annex-iii_en.pdf",
    "guideline_ich_q9r1.pdf": f"{ICH}/ICH_Q9(R1)_Guideline_Step4_2023_0126_0.pdf",
    "guideline_ich_q2r2.pdf": f"{ICH}/ICH_Q2(R2)_Guideline_2023_1130_ErrorCorrection_2025.pdf",
    "guideline_ich_m4q.pdf": f"{ICH}/M4Q_R1_Guideline.pdf",
    "guideline_ich_q12.pdf": f"{ICH}/Q12_Guideline_Step4_2019_1119.pdf",
    "concept_paper_ich_m4q.pdf": f"{ICH}/ICH_M4Q-R2_ConceptPaper_Endorsed_2021_1115.pdf",
    "slides_ich_m4q.pdf": f"{ICH}/M4Q(R2)_Step%202_Slides%20to%20Accompany%20Consultation_2025_0624_SEC.pdf",
    "consent_nct06545656.pdf": f"{CT}/56/NCT06545656/ICF_000.pdf",
    "consent_nct05318040.pdf": f"{CT}/40/NCT05318040/ICF_000.pdf",
    "consent_nct06529081.pdf": f"{CT}/81/NCT06529081/ICF_000.pdf",
    "leaflet_whopar_in018.pdf": f"{WHOPAR}/IN018part4v1_0.pdf",
    "leaflet_whopar_ma194.pdf": f"{WHOPAR}/MA194part4v1_0.pdf",
    "procedure_who_vaccines.pdf": "https://extranet.who.int/prequal/sites/default/files/document_files/Revised-PQ_VaccinesProcedure_June2026_0.pdf",
    "guideline_who_qc_labs.pdf": "https://extranet.who.int/prequal/sites/default/files/document_files/trs1003-annex3-quality-control-laboratories.pdf",
    "gmp_eu_chapter4.pdf": f"{EC}/chapter4_01-2011_en_0.pdf",
    "gmp_eu_annex11.pdf": f"{EC}/annex11_01-2011_en_0.pdf",
    "gmp_eu_site_master_file.pdf": f"{EC}/2011_site_master_file_en_0.pdf",
    "safety_data_sheet_914b.pdf": "https://tsapps.nist.gov/srmext/msds/914B-MSDS.pdf",
    "guideline_who_mqas.pdf": "https://sites.bu.edu/qualityofmedicalproducts/files/2017/06/2014-WHO-MQAS-TRS986-annex3.pdf",
}
LIMIT = 40 * 1024 * 1024


def fetch_host(items):
    """One request at a time per site."""
    out, tries = [], 0
    for name, url in items:
        path, part = FILES / name, FILES / (name + ".part")
        try:
            if not path.exists():
                if tries:
                    time.sleep(8)           # be gentle: one request every few seconds
                tries += 1
                # curl checks certificates against the operating system's list.
                done = subprocess.run(
                    ["curl", "-sSfL", "--proto", "=https", "--proto-redir", "=https", "-m", "90",
                     "--retry", "2", "--retry-delay", "20", "--max-filesize", str(LIMIT),
                     "-A", "document-pipeline-test/0.1", "-o", str(part), url], capture_output=True, text=True)
                if done.returncode:
                    raise ValueError(done.stderr.strip()[:120])
                head = part.read_bytes()[:1024]
                if not (b"%PDF-" in head or (name.endswith(".docx") and head.startswith(b"PK"))):
                    raise ValueError("the site did not send a document")
                part.replace(path)
            data = path.read_bytes()
            out.append({"file": name, "url": url, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
        except (ValueError, OSError) as exc:
            part.unlink(missing_ok=True)
            out.append({"file": name, "url": url, "error": str(exc)})
    return out


if __name__ == "__main__":
    FILES.mkdir(exist_ok=True)
    hosts = {}
    for item in SOURCES.items():
        hosts.setdefault(urlparse(item[1]).netloc, []).append(item)
    with ThreadPoolExecutor(len(hosts)) as pool:
        rows = [r for part in pool.map(fetch_host, hosts.values()) for r in part]
    rows.sort(key=lambda r: r["file"])
    (HERE / "sources.json").write_text(json.dumps(rows, indent=1), "utf-8")
    for r in rows:
        print(f"{r['file']:32}", r.get("error") or f"{r['bytes'] / 1024:,.0f} KB")
