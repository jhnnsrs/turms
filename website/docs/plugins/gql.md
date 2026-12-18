---
sidebar_position: 7
sidebar_label: "Inline gql"
---

# Inline gql

Write operations as string literals next to the code that runs them. The `GqlPlugin`
generates a `gql` function with one overload per string, returning the class generated
for that string, so the type checker knows the result without a `.graphql` file.

```python
from your_app.api.schema import gql

GetCountry = gql("""
query get_country($code: ID!) {
  country(code: $code) { name capital }
}
""")

reveal_type(GetCountry)  # type[Get_country]
```

### Configuration

```yaml
projects:
  default:
    schema: https://countries.trevorblades.com/
    extensions:
      turms:
        out_dir: your_app/api
        gql_sources: your_app/**/*.py # scanned for gql("...") calls
        # gql_function: gql           # name of the generated function
        # gql_module: your_app.api    # where gql is imported from, if not out_dir
        plugins:
          - type: turms.plugins.fragments.FragmentsPlugin
          - type: turms.plugins.operations.OperationsPlugin
          - type: turms.plugins.gql.GqlPlugin # after operations and fragments
            fallback: false # true: unknown strings are a deprecated overload returning Any
```

`documents` is optional: inline strings and `.graphql` files can be mixed, and may
spread each other's fragments.

### What gets generated

```python
_GQL_DOCUMENTS: dict[str, Any] = {"\nquery get_country(...)...": Get_country}


@overload
def gql(source: Literal["\nquery get_country(...)..."]) -> type[Get_country]: ...
@overload
def gql(source: Literal["..."]) -> type[...]: ...
def gql(source: str) -> Any:
    return _GQL_DOCUMENTS[source]  # LookupError for an ungenerated string
```

### Watching

`turms watch` also watches `.py` files when `gql_sources` is set, and regenerates only
when the set of gql strings changed. Until it has, an edited string is a type error
("No overloads for gql match").

### Several projects

A call counts only when its `gql` is imported from the project's generated module
(`out_dir`, or `out_dir.<generated_name>`; set `gql_module` otherwise). With several
projects each string goes to the schema it imports from:

```python
from your_app.api.mikro.schema import gql as mikro_gql
from your_app.api.rekuest.schema import gql as rekuest_gql
```

`turms gen` builds all projects; `turms watch` takes one per process.

### Rules

- One named operation, or one fragment, per string; it must be a literal (no f-strings).
- Matching is on the exact string, whitespace included.
- Inline operations are left out of the client and funcs plugins.
- A `gql` call in a module the generated code itself imports (a trait, base or scalar)
  is refused: it would be a circular import.

See [`examples/inline-gql`](https://github.com/jhnnsrs/turms/tree/main/examples/inline-gql).
