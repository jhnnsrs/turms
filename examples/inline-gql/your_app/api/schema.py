from pydantic import BaseModel, Field
from typing import Any, Literal, overload

class Continent(BaseModel):
    """No documentation"""
    typename: Literal['Continent'] = Field(alias='__typename', default='Continent')
    code: str
    name: str

    class Meta:
        """Meta class for Continent"""
        document = 'fragment Continent on Continent {\n  code\n  name\n  __typename\n}'
        name = 'Continent'
        type = 'Continent'

class Get_countryCountry(BaseModel):
    """No documentation"""
    typename: Literal['Country'] = Field(alias='__typename', default='Country')
    name: str
    capital: str | None = Field(default=None)
    continent: Continent

class Get_country(BaseModel):
    """No documentation found for this operation."""
    country: Get_countryCountry | None = Field(default=None)

    class Arguments(BaseModel):
        """Arguments for get_country """
        code: str

    class Meta:
        """Meta class for get_country """
        document = 'fragment Continent on Continent {\n  code\n  name\n  __typename\n}\n\nquery get_country($code: ID!) {\n  country(code: $code) {\n    name\n    capital\n    continent {\n      ...Continent\n      __typename\n    }\n    __typename\n  }\n}'
_GQL_DOCUMENTS: dict[str, Any] = {'\nfragment Continent on Continent {\n  code\n  name\n}\n': Continent, '\nquery get_country($code: ID!) {\n  country(code: $code) {\n    name\n    capital\n    continent {\n      ...Continent\n    }\n  }\n}\n': Get_country}

@overload
def gql(source: Literal['\nfragment Continent on Continent {\n  code\n  name\n}\n']) -> type[Continent]:
    ...

@overload
def gql(source: Literal['\nquery get_country($code: ID!) {\n  country(code: $code) {\n    name\n    capital\n    continent {\n      ...Continent\n    }\n  }\n}\n']) -> type[Get_country]:
    ...

def gql(source: str) -> Any:
    try:
        return _GQL_DOCUMENTS[source]
    except KeyError:
        raise LookupError('gql string not generated, run turms: ' + repr(source[:60])) from None