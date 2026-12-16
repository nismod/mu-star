# Economic activity and trade

In order to understand the finer geographical scale at which the economy is organised, we introduce modelling methods allowing to disaggregate reported national statistics for economic output onto a fine spatial indexed grid. The methodology fits into the inverse problem theory and in this context observed data is taken and a model that produces this data under some constraint and sometimes limited prior knowledge about a pheomenon is developped. In the following sections, the model, input data and output schema will be described.

## Data

The input data come from various sources including academic, open source, crowd sourced, and official accounts. The full list has been put together into a catalogue available upon request. The econometric model uses OvertureMaps as it's primary source of points of interest (POIs), for which the exact coordinates and a categorical classification are known, the

![](img/economics/flowchart.png)

### Sectorial coverage

Coverage of selected entries of our data catalogue:

![](img/economics/isic_section_coverage.png)


# Methods

<!--

General flow for this section:

inverse problem theory -\> bayesian approach, hierarchical

Bayesian methods have found a very wide range of applications in particular inverse problems.

\- Bayesian modelling - Inverse problems - Managing the different scales - Using sampling to produce 'scenario' like outputs that are combined with likelihood - Software implementation with scalenav, pymc

[@totoBayesianPredictiveInference2010]

-->

## Process

The method involves three main steps:

- Data Collection and Preprocessing: data are downloaded, transformed into consistent file formats, and allocated to spatial units, providing proxies, priors and constraints for the modelling.
- Downscaling: a Bayesian hierarchical model integrates geospatial variables (e.g., population density, infrastructure distribution, night-time light emissions, and land use classifications) and coarse-resolution constraints on spatial, sectoral economic activity.
- Validation: datasets representing aggregations of spatial, sectoral activity, some with limited geographical coverage, are used to validate our downscaled economic distributions.

There are multiple sources for global data covering different sectors of economic activity and physical features, available at different resolutions, covering different time periods, and provided in different formats and coordinate systems.

Inputs are taken from: multi-regional input-output tables for national, sectoral production[@lenzenGlobalMRIOLab2017], non-residential built-up area [@europeancommission.jointresearchcentre.GHSLDataPackage2023], and points of interest and land use from Overture Maps[^1] and OpenStreetMap[@OpenStreetMap].

Validation data sets include: combined national/sub-national sectoral value added from the World Development Indicators[@WDI], the CIA World Factbook[^2], [@wenzDOSEGlobalData2023] and the US Bureau of Economic Analysis[^3] county level economic activity.

Data is projected onto the H3 grid[^4]. Raster data cell centroids are projected onto H3 at a resolution higher than the raster cell size, then a Voronoi tessellation fills any gaps in the H3 grid. Points are allocated directly to their H3 cell. Polygons are allocated to all contained H3 cells. The resolution for projection of vector features is chosen to cover the equivalent of a small building block, $\approx 100$ meters.

The multi-faceted nature of the problem, which takes into account prior knowledge on the spatial locations, general law of distribution of economic output, as well as expert knowledge on certain sectors naturally fits into a Bayesian framework. A Bayesian hierarchical model (BHM) [@songBayesianHierarchicalDownscaling2014] allows modelling complex phenomena relying both on prior information, which can be obtained by the modeller from a mix of expert sources, but also integrate a stochastic approach to parameter exploration. The model step is realised by running a Markov Chain Monte Carlo (MCMC) process, leading to a posterior distribution. The output of this process incorporates our prior beliefs and adjusts them based on likelihoods given observed data.

The core of the model can be summarised as follows:

$$
\mathbf{W} = SkewNormal(\mu,\kappa)
$$

$$
\mathbf{Y} = LogNorm(\textbf{W} * \textbf{X},\sigma)
$$

Where $W$ is the matrix of econometric weights for which the mean($\mu$) and standard deviation($\kappa$) are fixed using available information on the input proxy data and the constraints, $X$ is a matrix of proxy variables index representing rescaled and normalised input proxy data, $Y$ is a matrix containing per sector per location output samples, $\sigma$ is the uncertainty, taken as a fixed fraction of the lognormal mean. This sampling is performed under the following constraints:

$$\sum_{i\in \mathcal{G}_{\lambda},j\in \mathcal{S}_{\zeta}}\textbf{Y}_{ij} = \mathcal{V}^{(\lambda \zeta)}
$$

where $\mathcal{G}_{\lambda}$ is a unit of the geographical constraint, $\mathcal{S}_{\zeta}$ is a unit of the sectoral constraint, and $\mathcal{V}^{(\lambda \zeta)}$ is the corresponding region and sector aggregated value at the resolution of the constraint.

## Spatial Representation and Indexing

<figure id="hierarchies">

<div style="display: flex; justify-content: center; gap: 15px; flex-wrap: wrap;">

<figure id="spat_hierarchy" style="margin: 0; max-width: 45%;">

<img src="img/economics/METHODS/spat_hierarchy_plot_2.png" alt="image" />

</figure>

<figure id="sect_hierarchy" style="margin: 0; max-width: 45%;">

<img src="img/economics/METHODS/sector_levels_plot_light.png" alt="image" />

</figure>

<figcaption> Spatial and Sectorial hierarchies </figcaption>

</div>

</figure>

## Pycnophylactic Condition

\- From a strict conditioning[@toblerSmoothPycnophylacticInterpolation1979], to a flexible one allowing for an uncertainty on the reported macro level data, and less penalising for the model.

The macro level data, expressed as a sum of micro level observations combined :

$$
G = \sum_j S_j
$$

$$
\hat{G} \sim  \mathcal{N}(G, \sigma_G)
$$


$\sigma_G=0.1*G$ allowing for a standard deviation of $10\%$ of the observed value. In this formulation, the observed reported is interpreted as the expected value of a normal distribution.

$$
E[\hat{G}] = G
$$

$$
\hat{S_j} \sim LogNorm(\mu_{S_j}, \sigma_{S_j})
$$



The constraint is implemented through the use of aggregation operators, $G$ and $R$, that perform the necessary spatial and sectorial aggregation to obtain a constraint resolution level value of the output. This value can then be checked against the constraint.

$$
R\equiv \{r_{ij}\} = \begin{cases}
1 & \text{if location j is in region i} \cr
0 & \text{if not}
\end{cases}
$$

$$
G\equiv \{g_{ij}\} = \begin{cases}
1 & \text{if sector j is part of industry i} \cr
0 & \text{if not}
\end{cases}
$$

The successive application of these aggregation operators to an output tensor ($n_{locations}\times n_{sectors}$) provides a tensor containing modelled outputs aggregated to the same spatial and sectoral resolution as the constrain. At this level of resolution, the likelihood function can be applied and comparison can be made with the available data.

<!--
## Spatial modelling

## Bayesian Modelling

## Econometrics
-->

<!-- ### Traditional proxies

Very common in the spatial econometric literature is the use of night time lights (NTL) as a proxy for the intensity of economic activity, this -->

[@anselinSpatialEconometrics1988]

$$
Y_i \approx \sum_k w_k X_k
$$

$$
\omega_k \sim \mathcal{N}(\mu_W,\sigma_W)
$$

Visually, the model is represented as follows :

![Graph representation of the model.](img/economics/METHODS/MUS_model_graph.png)


## Model runs

A model run takes hours and needs the private `globdata` package, so other
parts of the workflow never start one. They read one pinned run, named by
`local_econ.model_run` in `config/config.yaml`:

```
data/processed/socio-economic/bhm/models/<model name>/<model_run>/MUS_output.parquet
```

The model name comes from the settings in `econ_model_setup.smk` (model
freeze, region, H3 resolution, sections), for example
`hylas_mauritius_h3_9_s_CDEFGHIJKLMNOPQRS`. The run label is normally the
date the run started. `globdata-run` writes into a folder named with the
hour it started; `econ_modelling` moves its contents to the run label, so
that the path is stable.

To make a new run, set a new `model_run` and run:

```
snakemake -c8 data/processed/socio-economic/bhm/models/<model name>/<model_run>/.globdata-run-complete
```

If the pinned run is missing, rules that read it fail on the missing input.
Share a run used for results by copying its folder to the shared drive, so
that others start from the same snapshot.

## Model output

The model predicts gross output at basic prices for ISIC sections C to S,
from the national accounts (2024, converted from MUR to USD at
`local_econ.rupees_per_usd`). Sections A (agriculture), B (mining), T and U
are not predicted. The output covers Mauritius and Rodrigues, at H3
resolution 9, and only cells with activity.

`MUS_output.parquet` has one row per cell and section: `h3_id`, `geometry`,
`osm_<section>_var` (posterior mean of the section's output; null on rows of
other sections), `y_total_var`, `y_std_var` (posterior standard deviation)
and `std_frac`.

`economic_activity_h3` turns it into one row per cell:
`data/processed/economy/economic-activity.parquet`, with `h3_index`,
`output_<section>` and `output_std_<section>`.

## Jobs per cell

Other analyses need where people work, not output. Land transport uses jobs
per cell as the destinations of journeys to work. `economic_jobs_h3` shares
out each section's employment over cells by the cell's share of that
section's modelled output:

$$
\text{jobs}_{c,s} = E_s \frac{Y_{c,s}}{\sum_{c'} Y_{c',s}}
$$

where $E_s$ is employment in section $s$ and $Y_{c,s}$ is the modelled
output of section $s$ in cell $c$.

Only each cell's share of a section's output is used. So the currency,
price year and measure of the output (gross output rather than value
added) cancel out, and so would any uniform adjustment within a section,
such as removing global business companies or imputed rent. This does
assume that output per worker is the same across a section's cells.

**Employment.** $E_s$ is the 2022 census employed population by industry
section (Volume VII, Table CA3, Republic of Mauritius, both sexes;
`economic_employment_by_section`). The census year differs from the
national accounts year (2024) on purpose: 2022 matches the census residents
and the journey-to-work table (CA27) that use these jobs, so all of the
demand side is one year. The section mix changes little over two years. A
reconciliation with the Digest of Labour Statistics (Table 1.4, by industry
group) is written next to the table.

**Sections with no jobs.** Employment in sections A, B, T and U, and
employment with industry not stated, is not allocated, because the model
gives these sections no locations. Agricultural workers (section A) often
live near the estates they work on. Users that need a closed total, such as
land transport, rescale jobs to employed residents, which spreads these
workers over the other sections' locations. `jobs-by-section.csv` lists
what was allocated.

Output: `data/processed/economy/{zoning}/jobs.parquet` (for example
`h3-r8`), with `h3_index`, `jobs`, `output` and `jobs_<section>`. Cells are
rolled up from the model's resolution to the zoning resolution.

Land transport checks the jobs against the census workplace totals by
district (CA27 columns); see the transport chapter.

## Utilities Access and Network Interdependence


Using a graph voronoi network partitioning[erwigGraphVoronoiDiagram2000], the interconnection between an economic sector and the different utilities is investigated further. This method provides a deeper understanding[@molnarCommunityDetectionDirected2023] into the spatial layout of different networked infrastructure systems and the cluster structure emerging from the facilities location and the nearest accessible region around them. This in turn provides key insights into which infrastructures support the largest economic output across the studied region.

Two rules do this work, so that the join can be reused without redrawing maps:

- `econ_utilities` joins road nodes and model cells to the catchments of the
  water and wastewater plants, substations and main roads. It writes tables to
  `data/processed/economy/utilities/` and makes no figures.
- `econ_utilities_plots` reads those tables and draws the asset, catchment and
  per-section output maps in `figures/economic/utilities/`.

## Plots of output and jobs

`plot_economic_output_and_jobs` reads only `economic-activity.parquet` and the
jobs tables, so it needs neither the model run nor `globdata`:

```sh
snakemake -c1 figures/economic/output-and-jobs/h3-r8
```

It writes maps of total output and jobs per cell, small maps of output for each
section, output and jobs by section, and the share of each held by the largest
cells.

<!-- Estimating the dependence of the economic sectors on the main utilities sectors -->

<!--
## Expanding the baseline model

When additional data is availbale, it can be used to either validate sectorial level outputs, or become part of the prior. -->

[^1]: https://overturemaps.org/

[^2]: https://www.cia.gov/the-world-factbook/

[^3]: https://www.bea.gov/

[^4]: https://h3geo.org/
