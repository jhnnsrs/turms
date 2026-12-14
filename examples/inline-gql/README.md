# Inline documents with `gql`

Operations written next to the code that uses them, typed per string by the
`GqlPlugin`. No `.graphql` files.

```python
# your_app/queries.py
from your_app.api.schema import gql

GetCountry = gql("""
query get_country($code: ID!) {
  country(code: $code) { name capital continent { ...Continent } }
}
""")  # type[Get_country]
```

## Generate

```bash
turms gen      # once
turms watch    # or: regenerate whenever a gql string changes
```

`gql_sources` (see `graphql.config.yaml`) is the glob scanned for `gql("...")`
calls. A string edited since the last run is a type error until turms has run
again.

## Run

```bash
pip install rath aiohttp pydantic
python main.py
```
