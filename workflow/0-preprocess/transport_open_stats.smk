"""Open Statistics Mauritius data for the land and inter-island transport workflows.

Downloads published Statistics Mauritius workbooks (original file names kept)
and extracts two small tables, in the schemas of docs/src/transport-data.md:

    Digest of Education Statistics 2025 ──────────────────────> enrolment by district and level (item 10 scaling)
    Digest of Tourism + Digest of Rodrigues Statistics ───────> published inter-island traffic (item 21 source table)

The Digest of Labour Statistics is downloaded here for the economics
workflow (economy.smk), which compares census employment by section with it.

Each extraction script fails if a table does not look as expected or a total
check fails (district sums). The reference years and sources are fixed by the
constants and rule parameters below.

The digests below are the latest issues found on
2026-11-15; update the file names when newer issues are published.

Run all with:
    snakemake -c1 data/processed/education/enrolment-by-district-level.csv \
        data/incoming/Infrastructure/Transport/interisland/traffic-published.csv
"""

OS_SCRIPTS = "workflow/0-preprocess"
OS_STATS = "{data}/incoming/Socio-economic/StatisticsMauritius"
OS_BASE = "https://statsmauritius.govmu.org"

# name of the downloaded file -> URL (the file name is the published one)
OS_DOWNLOADS = {
    # Digest of Labour Statistics 2025: Table 1.4 employment by industry (CMPHS + SEE), 2023-2025.
    # Read by economic_employment_by_section (economy.smk) for its reconciliation.
    "Digest_Labour_Yr25_280926.xlsx": f"{OS_BASE}/Documents/Statistics/Digests/Labour/Digest_Labour_Yr25_280926.xlsx",
    # Digest of Education Statistics 2025: Tables 120, 122, 132, 140
    "Digest_Edu_Yr2025_150426.xlsx": f"{OS_BASE}/Documents/Statistics/Digests/Education/Digest_Edu_Yr2025_150426.xlsx",
    # Digest of International Travel and Tourism Statistics 2025: Tables 2a and 2b
    "Digest_Tourism_Yr25_290926.xlsx": f"{OS_BASE}/Documents/Statistics/Digests/Tourism/Digest_Tourism_Yr25_290926.xlsx",
    # Digest of Rodrigues Statistics 2025: Tables 20, 22, 30
    "Digest_Rod_Yr25_040926.xlsx": f"{OS_BASE}/Documents/Statistics/Digests/Rodrigues/Digest_Rod_Yr25_040926.xlsx",
}

OS_EDUCATION_YEAR = 2025

OS_OUT_EDU = "{data}/processed/education"
OS_OUT_IIT = "{data}/incoming/Infrastructure/Transport/interisland"


wildcard_constraints:
    stats_file="|".join(k.replace(".", r"\.") for k in OS_DOWNLOADS),


rule transport_open_stats_download:
    """
    Download one Statistics Mauritius workbook, keeping its published name.
    Polite: waits a second before the request and fails on any HTTP error.

    Test with:
    snakemake -c1 data/incoming/Socio-economic/StatisticsMauritius/Digest_Edu_Yr2025_150426.xlsx
    """
    output:
        workbook=f"{OS_STATS}/{{stats_file}}",
    params:
        url=lambda wc: OS_DOWNLOADS[wc.stats_file],
    shell:
        """
        sleep 1
        curl --fail --silent --show-error --location --retry 2 --retry-delay 5 --max-time 300 \
            --user-agent "mu-star open-data download" --output {output.workbook} "{params.url}"
        """


rule transport_open_stats_enrolment:
    """
    Primary and secondary schools and enrolment by district (nine districts of
    the Island of Mauritius; Rodrigues as a whole), 2025, to scale placeholder
    school capacities. The digest publishes no school-by-school list.

    Test with:
    snakemake -c1 data/processed/education/enrolment-by-district-level.csv
    """
    input:
        digest=f"{OS_STATS}/Digest_Edu_Yr2025_150426.xlsx",
        script=f"{OS_SCRIPTS}/transport_open_stats_enrolment.py",
    output:
        table=f"{OS_OUT_EDU}/enrolment-by-district-level.csv",
    params:
        year=OS_EDUCATION_YEAR,
    shell:
        """
        python {input.script} --digest {input.digest} --year {params.year} \
            --source-name "Statistics Mauritius, Digest of Education Statistics 2025 (Digest_Edu_Yr2025_150426.xlsx)" \
            --output {output.table}
        """


rule transport_open_stats_traffic:
    """
    Published passenger and freight movements between Mauritius and Rodrigues
    (annual; arrivals in and departures from Rodrigues; all passengers; freight
    exported from Rodrigues in tonnes by commodity). Nothing is published for
    Agalega or St Brandon, nor for freight from Mauritius to Rodrigues. A
    source table for a later step: not keyed by link_id.

    Test with:
    snakemake -c1 data/incoming/Infrastructure/Transport/interisland/traffic-published.csv
    """
    input:
        tourism=f"{OS_STATS}/Digest_Tourism_Yr25_290926.xlsx",
        rodrigues=f"{OS_STATS}/Digest_Rod_Yr25_040926.xlsx",
        script=f"{OS_SCRIPTS}/transport_open_stats_traffic.py",
    output:
        table=f"{OS_OUT_IIT}/traffic-published.csv",
    shell:
        """
        python {input.script} --tourism {input.tourism} --rodrigues {input.rodrigues} \
            --tourism-source "Statistics Mauritius, Digest of International Travel and Tourism Statistics 2025 (Digest_Tourism_Yr25_290926.xlsx)" \
            --rodrigues-source "Statistics Mauritius, Digest of Rodrigues Statistics 2025 (Digest_Rod_Yr25_040926.xlsx)" \
            --output {output.table}
        """
