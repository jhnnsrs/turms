from your_app.api.schema import gql

ContinentFragment = gql("""
fragment Continent on Continent {
  code
  name
}
""")

GetCountry = gql("""
query get_country($code: ID!) {
  country(code: $code) {
    name
    capital
    continent {
      ...Continent
    }
  }
}
""")
