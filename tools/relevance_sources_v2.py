"""Fixed site and page allowlist for the second relevance experiment."""

from typing import NamedTuple


class Site(NamedTuple):
    split: str
    kind: str
    origin: str
    paths: tuple[str, ...]


def site(split: str, kind: str, origin: str, paths: str) -> Site:
    return Site(split, kind, "https://" + origin, tuple(paths.split()))


SITES = (
    site("train", "docs", "doc.rust-lang.org", """
        /book/ch02-00-guessing-game-tutorial.html /book/ch03-01-variables-and-mutability.html
        /book/ch04-01-what-is-ownership.html /book/ch06-01-defining-an-enum.html
        /book/ch09-02-recoverable-errors-with-result.html /book/ch10-02-traits.html
        /cargo/reference/manifest.html /cargo/reference/features.html /cargo/commands/cargo-test.html
    """),
    site("train", "docs", "go.dev", """
        /doc/ /doc/modules/gomod-ref /doc/effective_go /doc/tutorial/fuzz /doc/diagnostics
        /doc/tutorial/create-module /doc/tutorial/getting-started /doc/tutorial/workspaces
    """),
    site("train", "docs", "www.postgresql.org", """
        /docs/current/functions-aggregate.html /docs/current/datatype-numeric.html
        /docs/current/sql-createindex.html /docs/current/backup.html /docs/current/mvcc.html
        /docs/current/functions-string.html /docs/current/sql-select.html /docs/current/datatype-json.html
    """),
    site("train", "docs", "kubernetes.io", """
        /docs/concepts/workloads/controllers/deployment/ /docs/concepts/services-networking/service/
        /docs/concepts/configuration/configmap/ /docs/concepts/storage/persistent-volumes/
        /docs/reference/access-authn-authz/rbac/ /docs/concepts/workloads/controllers/job/
        /docs/concepts/overview/working-with-objects/labels/ /docs/concepts/services-networking/ingress/
    """),
    site("train", "docs", "docs.djangoproject.com", """
        /en/5.2/ref/models/querysets/ /en/5.2/ref/middleware/ /en/5.2/topics/auth/default/
        /en/5.2/topics/forms/ /en/5.2/topics/cache/ /en/5.2/topics/http/urls/
        /en/5.2/topics/testing/overview/ /en/5.2/ref/settings/
    """),
    site("train", "docs", "www.sphinx-doc.org", """
        /en/master/usage/restructuredtext/directives.html /en/master/usage/configuration.html
        /en/master/usage/extensions/autodoc.html /en/master/usage/restructuredtext/basics.html
        /en/master/usage/quickstart.html /en/master/usage/extensions/intersphinx.html
        /en/master/usage/extensions/napoleon.html /en/master/usage/builders/index.html
    """),
    site("train", "docs", "pandas.pydata.org", """
        /docs/user_guide/merging.html /docs/user_guide/timeseries.html /docs/reference/api/pandas.read_csv.html
        /docs/user_guide/categorical.html /docs/user_guide/io.html /docs/user_guide/groupby.html
        /docs/user_guide/indexing.html /docs/user_guide/missing_data.html
    """),
    site("train", "docs", "flask.palletsprojects.com", """
        /en/stable/quickstart/ /en/stable/config/ /en/stable/blueprints/ /en/stable/testing/
        /en/stable/patterns/ /en/stable/deploying/ /en/stable/errorhandling/ /en/stable/api/
    """),
    site("train", "docs", "numpy.org", """
        /doc/stable/user/absolute_beginners.html /doc/stable/user/basics.broadcasting.html
        /doc/stable/user/basics.indexing.html /doc/stable/user/basics.types.html
        /doc/stable/reference/routines.linalg.html /doc/stable/reference/routines.random.html
        /doc/stable/reference/routines.sort.html /doc/stable/reference/routines.statistics.html
    """),
    site("train", "docs", "docs.scipy.org", """
        /doc/scipy/reference/optimize.html /doc/scipy/reference/stats.html
        /doc/scipy/reference/signal.html /doc/scipy/reference/integrate.html
        /doc/scipy/reference/interpolate.html /doc/scipy/reference/linalg.html
        /doc/scipy/reference/sparse.html /doc/scipy/reference/fft.html
    """),
    site("train", "docs", "matplotlib.org", """
        /stable/users/explain/quick_start.html /stable/users/explain/figure/figure_intro.html
        /stable/users/explain/colors/colormap-manipulation.html
        /stable/api/pyplot_summary.html /stable/gallery/index.html
        /stable/api/axes_api.html /stable/users/explain/axes/legend_guide.html
    """),
    site("train", "docs", "duckdb.org", """
        /docs/stable/sql/introduction /docs/stable/sql/query_syntax/select
        /docs/stable/data/csv/overview /docs/stable/data/parquet/overview
        /docs/stable/sql/functions/aggregates /docs/stable/sql/functions/list
        /docs/stable/sql/statements/create_table /docs/stable/clients/python/overview
    """),
    site("train", "docs", "docs.rs", """
        /serde/latest/serde/ /tokio/latest/tokio/ /rayon/latest/rayon/
        /clap/latest/clap/ /anyhow/latest/anyhow/ /regex/latest/regex/
        /thiserror/latest/thiserror/ /reqwest/latest/reqwest/
    """),
    site("train", "forms", "getbootstrap.com", """
        /docs/5.3/forms/overview/ /docs/5.3/forms/form-control/ /docs/5.3/forms/select/
        /docs/5.3/forms/checks-radios/ /docs/5.3/forms/range/ /docs/5.3/forms/validation/
        /docs/5.3/examples/checkout/ /docs/5.3/examples/navbar-fixed/ /docs/5.3/examples/dashboard/
        /docs/5.3/examples/album/ /docs/5.3/examples/sign-in/
    """),
    site("train", "forms", "designsystem.digital.gov", """
        /components/ /components/checkbox/ /components/radio-buttons/ /components/combobox/
        /components/date-picker/ /components/file-input/ /components/table/ /components/header/
        /components/select/ /components/text-input/ /components/time-picker/
    """),
    site("train", "gov", "digital.gov", """
        / /resources/ /guides/ /events/ /topics/accessibility/ /topics/content-strategy/
        /topics/plain-language/ /topics/user-experience/
    """),
    site("train", "gov", "www.census.gov", """
        / /data.html /programs-surveys.html /topics/population.html /topics/housing.html
        /topics/education.html /quickfacts/ /data/developers.html
    """),
    site("train", "gov", "www.usgs.gov", """
        / /products/data /products/maps /programs /science /centers
        /mission-areas/water-resources /mission-areas/natural-hazards
    """),
    site("train", "gov", "www.nasa.gov", """
        / /missions/ /humans-in-space/ /earth/ /solar-system/ /technology/
        /learning-resources/ /aeronautics/
    """),
    site("train", "gov", "www.gov.uk", """
        / /browse /browse/education /browse/driving /browse/working /browse/environment-countryside
        /browse/benefits /browse/abroad /government/organisations /search/all
    """),
    site("train", "app", "codemirror.net", """
        / /try/ /examples/ /examples/decoration/ /examples/autocompletion/
        /examples/selection/ /examples/tab/ /examples/read-only/
    """),
    site("train", "app", "mermaid.live", "/ /edit /view"),
    site("validation", "docs", "htmx.org", """
        /docs/ /examples/ /examples/click-to-edit/ /examples/bulk-update/
        /examples/active-search/ /examples/value-select/ /examples/inline-validation/
    """),
    site("validation", "gov", "www.weather.gov", """
        / /safety/ /forecastmaps /gis/ /documentation/services-web-api
    """),
    site("validation", "docs", "docs.astro.build", """
        /en/getting-started/ /en/basics/astro-pages/ /en/guides/routing/
        /en/guides/content-collections/ /en/reference/configuration-reference/
    """),
    site("eval", "wiki", "en.wikipedia.org", """
        /wiki/Antarctic_Circumpolar_Current /wiki/Oslo_Metro /wiki/Roman_concrete
        /wiki/Graph_coloring /wiki/Water_clock /wiki/International_Standard_Book_Number
    """),
    site("eval", "github", "github.com", """
        /encode/httpx/issues /encode/httpx/pulls /encode/httpx/releases
        /pallets/jinja/issues /pallets/jinja/pulls /pallets/jinja/releases
        /Textualize/rich/issues /Textualize/rich/pulls /Textualize/rich/releases
    """),
    site("eval", "gov", "data.gov", "/ /metrics/ /open-gov/ /developer/ /about/"),
    site("eval", "app", "www.openstreetmap.org", "/ /about /help /copyright /export"),
    site("eval", "app", "developer.mozilla.org", """
        /en-US/play /en-US/docs/Web/HTML/Reference/Elements/input
        /en-US/docs/Web/API/URLSearchParams /en-US/docs/Web/CSS/Reference/Properties/grid-template-columns
    """),
)
