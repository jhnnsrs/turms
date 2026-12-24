import ast

from graphql import GraphQLSchema

from turms.config import GeneratorConfig
from turms.plugins.objects import ObjectsPlugin
from turms.run import generate_ast
from turms.stylers.default import DefaultStyler

from .utils import (
    unit_test_with,
)


def test_generation(multiple_forward_references_schema: GraphQLSchema) -> None:
    config = GeneratorConfig(defer_build=False)

    generated_ast = generate_ast(
        config,
        multiple_forward_references_schema,
        stylers=[DefaultStyler()],
        plugins=[
            ObjectsPlugin(),
        ],
    )

    forward_refs = []
    for node in generated_ast:
        if not isinstance(node, ast.Expr):
            continue
        if not isinstance(node.value, ast.Call):
            continue
        if not isinstance(node.value.func, ast.Attribute):
            continue
        if node.value.func.attr == "model_rebuild" and isinstance(
            node.value.func.value, ast.Name
        ):
            forward_refs.append(node.value.func.value.id)

    assert forward_refs, "expected model_rebuild() calls to be generated"
    assert forward_refs == sorted(forward_refs)

    unit_test_with(generated_ast, "")
