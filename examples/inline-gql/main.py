from rath import Rath
from rath.links.aiohttp import AIOHttpLink
from your_app.queries import GetCountry

rath = Rath(link=AIOHttpLink(endpoint_url="https://countries.trevorblades.com/"))

with rath:
    result = rath.query(GetCountry.Meta.document, {"code": "DE"})
    country = GetCountry(
        **result.data
    ).country  # typed: GetCountry is type[Get_country]

    if country:
        print(country.name, country.capital, country.continent.name)
