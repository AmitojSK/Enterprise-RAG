"""Generate the evaluation fixture corpus (needs the dev dependency ``fpdf2``).

One page per topic, with content we author, so the golden set's expected page
numbers are ground truth rather than guesses. Run from the repo root:

    python -m evals.build_corpus

The generated PDF is committed, so ``run_eval`` works without fpdf2; this script
only needs running to regenerate or extend the corpus.
"""

from pathlib import Path

from fpdf import FPDF

# (title, body) per page. The page number is the index, starting at 1.
# The topics are grouped into confusable clusters (several discount types, several
# scaling types, several storage/governance tools) ON PURPOSE: the near-duplicates
# are hard negatives, so retrieval and reranking are genuinely exercised rather than
# trivially correct. The golden set then asks questions that require discriminating
# within a cluster (e.g. Reserved vs Savings vs Committed-use).
PAGES = [
    # -- Compute pricing & discounts (cluster: easy to confuse) --
    ("On-Demand Pricing", "On-demand pricing charges per second or hour with no commitment and the highest unit rate, used for unpredictable or short-lived workloads."),
    ("Reserved Instances", "Reserved instances lock a specific instance family in a single region for a one or three year term in exchange for a large discount, best for steady predictable baselines."),
    ("Savings Plans", "Savings plans commit to an hourly dollar amount for one or three years and apply automatically across instance families, sizes, and regions, trading some specificity for flexibility."),
    ("Spot Instances", "Spot instances sell spare capacity at up to a ninety percent discount but can be reclaimed on two minutes notice, so they suit fault-tolerant, interruptible batch jobs."),
    ("Committed Use Discounts", "Committed use discounts give a discount for promising a minimum amount of vCPU and memory for a term, similar to reserved capacity but measured in resources rather than in named instances."),
    # -- Capacity management (cluster) --
    ("Rightsizing", "Rightsizing matches instance types to measured workload demand instead of over-provisioning, removing the waste of paying for idle capacity."),
    ("Autoscaling", "Autoscaling adds and removes capacity automatically as live demand changes, so you never pay for a permanently peak-sized fleet during quiet periods."),
    ("Scheduled Scaling", "Scheduled scaling changes capacity on a fixed time calendar, such as scaling down overnight and on weekends, for workloads with predictable daily patterns."),
    # -- Storage (cluster) --
    ("Storage Tiering", "Storage tiering automatically moves infrequently accessed objects to cheaper cold tiers while keeping them retrievable, reducing cost for aging data."),
    ("Lifecycle Policies", "Lifecycle policies expire or permanently delete objects after a set age, so you stop paying to store data you no longer need."),
    ("Snapshot Management", "Deleting orphaned disk snapshots and unattached volumes removes a common source of silent storage spend that no running workload is using."),
    # -- Governance & monitoring (cluster) --
    ("Tagging and Accountability", "A consistent resource tagging policy attributes every cost to a team or project, the foundation of accountability and chargeback."),
    ("Budgets and Alerts", "Budgets with threshold alerts notify owners the moment spend crosses a fixed limit, catching runaway cost early rather than at the end-of-month invoice."),
    ("Cost Anomaly Detection", "Cost anomaly detection uses machine learning on historical spend to flag unusual spikes automatically, catching problems a fixed budget threshold would miss."),
    ("Showback and Chargeback", "Showback reports each team its share of cost for visibility, while chargeback actually bills it back; both depend on accurate tagging."),
    # -- Networking --
    ("Data Transfer Costs", "Egress data transfer out of the cloud and across regions is billed per gigabyte and is often overlooked; keeping traffic within one region and using a CDN reduces it."),
]


def build() -> Path:
    pdf = FPDF()
    for index, (title, body) in enumerate(PAGES, start=1):
        pdf.add_page()
        pdf.set_font("Helvetica", "B", 22)
        pdf.cell(0, 20, f"{index}. {title}")
        pdf.ln(24)
        pdf.set_font("Helvetica", "", 13)
        pdf.multi_cell(0, 9, body)
    out_dir = Path(__file__).resolve().parent / "corpus"
    out_dir.mkdir(exist_ok=True)
    out_path = out_dir / "cloud-cost-guide.pdf"
    pdf.output(str(out_path))
    return out_path


if __name__ == "__main__":
    path = build()
    print(f"wrote {path} ({path.stat().st_size} bytes)")
