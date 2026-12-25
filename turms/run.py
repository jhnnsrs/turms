import ast
import gc
import glob
import json
import os
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from typing import Any, TextIO, cast

import yaml
from graphql import (
    GraphQLSchema,
    build_ast_schema,
    build_client_schema,
    parse,
    print_schema,
)
from pydantic import ValidationError
from rich import get_console

from turms.config import (
    ConfigProxy,
    GeneratorConfig,
    GraphQLConfigMultiple,
    GraphQLConfigSingle,
    GraphQLProject,
    LogFunction,
    SchemaType,
    print_logger,
)
from turms.helpers import (
    import_string,
    load_dsl_from_glob,
    load_dsl_from_url,
    load_introspection_from_glob,
    load_introspection_from_url,
)
from turms.names import MODULE_NAMES
from turms.parsers.base import Parser
from turms.plugins.base import Plugin
from turms.processors.base import Processor
from turms.registry import ClassRegistry
from turms.settle import settle_class
from turms.split import (
    BASE_MODULE,
    DOCUMENTS_MODULE,
    FLOW_LIMIT,
    GENERATED_PACKAGE,
    assign_module,
    flow_steps,
    split_tree,
)
from turms.stylers.base import Styler

from .errors import GenerationError

try:
    # Python 3.11+ ships a TOML parser; older versions get it from the `tomli`
    # backport that turms depends on there.
    import tomllib as _tomllib
except ImportError:  # pragma: no cover - only taken on python 3.10
    try:
        import tomli as _tomllib
    except ImportError:
        _tomllib = None


if _tomllib is not None:

    def toml_loader(file: TextIO) -> dict[str, Any]:
        return _tomllib.loads(file.read())

else:  # pragma: no cover - only reachable without the 3.10 backport installed

    def toml_loader(file: TextIO) -> dict[str, Any]:
        raise NotImplementedError("TOML not supported. Please install `tomli`")


def json_loader(file: TextIO) -> object:
    return json.loads(file.read())


SCANNABLE_FILE_NAMES = [
    "graphql.config.yaml",
    ".graphqlrc.yaml",
    "graphql.config.yml",
    ".graphqlrc.yml",
    "graphql.config.toml",
    ".graphqlrc.toml",
    "graphql.config.json",
    ".graphqlrc.json",
]

FILE_NAME_LOADERS = {
    "yaml": yaml.safe_load,
    "yml": yaml.safe_load,
    "toml": toml_loader,
    "json": json_loader,
}


def get_file_loader(file_name: str) -> Callable:
    try:
        return FILE_NAME_LOADERS[file_name.lower().split(".")[-1]]
    except AttributeError as err:
        raise GenerationError(
            f"File {file_name} is not supported. Please use one of {FILE_NAME_LOADERS.keys()}"
        ) from err


def load_projects_from_configpath(
    config_path: str, select: str = None
) -> dict[str, GraphQLProject]:
    """Loads the configuration from a configuration file

    Args:
        config_path (str): The path to the config file

    Returns:
        GraphQLConfig: The configuration
    """
    file_path, file_name = os.path.split(config_path)

    with open(config_path, encoding="utf-8") as file:
        loaded_dict = get_file_loader(config_path)(file)

    try:
        if "projects" in loaded_dict:
            projects = GraphQLConfigMultiple(**loaded_dict).projects
        else:
            projects = {"default": GraphQLConfigSingle(**loaded_dict)}
    except ValidationError as err:
        raise GenerationError(
            f"File {file_name} at {file_path} does not conform with turms."
        ) from err

    # Before the select, so `turms gen <one-project>` is checked too.
    _validate_external_modules(projects)

    if select:
        projects = {key: project for key, project in projects.items() if key == select}
        assert len(projects) >= 1, "At least one project must be selected"

    return projects


def _validate_external_modules(projects: dict[str, GraphQLProject]) -> None:
    """Check every ``external_modules`` entry that names a ``from_project``.

    The class names of an external type are derived from its GraphQL typename and
    the styler list, so two projects only agree on them while their stylers agree.
    Nothing reads the other project's *output*, only its configuration -- so there
    is no ordering dependency between the two, and no artifact to go stale.
    """
    for name, project in projects.items():
        for external in project.extensions.turms.external_modules:
            if external.from_project is None:
                continue

            source = projects.get(external.from_project)
            if source is None:
                raise GenerationError(
                    f"Project {name!r} says {external.module!r} comes from project "
                    f"{external.from_project!r}, which is not in this config. "
                    f"Known projects: {sorted(projects)}."
                )

            mine = [styler.model_dump() for styler in project.extensions.turms.stylers]
            theirs = [styler.model_dump() for styler in source.extensions.turms.stylers]
            if mine != theirs:
                raise GenerationError(
                    f"Projects {name!r} and {external.from_project!r} have different "
                    "stylers, so they would style the same GraphQL type into "
                    f"different class names. {name!r} would then import names "
                    f"{external.from_project!r} never exported. Give both the same "
                    "stylers, or pin the exceptions in external_modules[].names."
                )


def scan_folder_for_configs(folder_path: str = None) -> list[str]:
    """Scans a folder for config files

    Args:
        folder_path (str): The path to the folder

    Returns:
        List[str]: The list of config files
    """
    if folder_path is None:
        folder_path = os.getcwd()

    return [
        os.path.join(folder_path, file_name)
        for file_name in os.listdir(folder_path)
        if file_name.lower() in SCANNABLE_FILE_NAMES
    ]


def scan_folder_for_single_config(folder_path: str | None = None) -> str:
    """Scans a folder for one single config file

    Args:
        folder_path (str): The path to the folder

    Returns:
        str: The config file
    """

    configs = scan_folder_for_configs(folder_path=folder_path)

    if len(configs) == 0:
        raise GenerationError(
            f"No config files found in {folder_path}. Please use one of {SCANNABLE_FILE_NAMES}. Or use the --config flag to specify a config file."
        )

    if len(configs) != 1:
        raise GenerationError(
            f"Multiple config files found in {folder_path}. Please only have one of {SCANNABLE_FILE_NAMES}. Or use the --config flag to specify a config file."
        )

    return configs[0]


def write_code_to_file(code: str, outdir: str, filepath: str) -> str:
    if not os.path.isdir(outdir):  # pragma: no cover
        os.makedirs(outdir)

    generated_file = os.path.join(
        outdir,
        filepath,
    )

    with open(
        generated_file,
        "w",
        encoding="utf-8",
    ) as file:
        file.write(code)

    return generated_file


def write_modules(modules: dict[str, str], outdir: str) -> list[str]:
    """Writes the generated modules, by file path, and returns their paths.

    What an earlier run left in the package of a ``split`` is removed.
    """
    packages = {os.path.dirname(name) for name in modules} - {""}
    for package in packages:
        _clear_package(os.path.join(outdir, package))
    return [
        write_code_to_file(
            code, os.path.join(outdir, os.path.dirname(name)), os.path.basename(name)
        )
        for name, code in modules.items()
    ]


def _clear_package(folder: str) -> None:
    """Remove the modules of a package turms wrote, and refuse one it did not."""
    left = glob.glob(os.path.join(glob.escape(folder), "*.py"))
    if not left:
        return
    try:
        with open(os.path.join(folder, "__init__.py"), encoding="utf-8") as file:
            ours = GENERATED_PACKAGE in file.read()
    except FileNotFoundError:
        ours = False
    if not ours:
        raise GenerationError(
            f"`split` writes its modules to {folder}, which holds modules turms did not "
            "write. Move them."
        )
    for path in left:
        os.remove(path)


def write_schema_to_file(
    schema: GraphQLSchema,
    outdir: str,
    filepath: str,
    raw_dsl: str | None = None,
) -> str:
    """Dumps the schema next to the generated code.

    ``raw_dsl`` is the SDL exactly as the source served it. It is preferred over
    ``print_schema`` because graphql-core drops *custom directive applications*
    when it re-prints a schema: a ``@unionElementOf(...)`` sitting on an input
    type survives ``build_ast_schema`` but not ``print_schema``. Dumping the
    round-tripped form therefore produces an SDL that silently generates less
    code than the schema it came from, which makes the dump useless as an
    offline regeneration source. Only introspection-derived schemas (which never
    carry directive applications in the first place) fall back to printing.
    """
    if not os.path.isdir(outdir):  # pragma: no cover
        os.makedirs(outdir)

    generated_file = os.path.join(
        outdir,
        filepath,
    )

    with open(
        generated_file,
        "w",
        encoding="utf-8",
    ) as file:
        file.write(raw_dsl if raw_dsl is not None else print_schema(schema))

    return generated_file


def write_project(project: GraphQLProject, outdir: str, filepath: str) -> str:
    if not os.path.isdir(outdir):  # pragma: no cover
        os.makedirs(outdir)

    generated_file = os.path.join(
        outdir,
        filepath,
    )

    with open(
        generated_file,
        "w",
        encoding="utf-8",
    ) as file:
        file.write(project.model_dump_json(indent=4, by_alias=True))

    return generated_file


def gen(
    filepath: str | None = None,
    project_name: str | None = None,
    strict: bool = False,
    overwrite_path: str | None = None,
) -> None:
    """Generates  Code according to the config file

    Args:
        filepath (str, optional): The filepath of  graphqlconfig. Defaults to "graphql.config.yaml".
        project (str, optional): The project within that should be generated. Defaults to None.
    """

    if filepath is None:
        filepath = scan_folder_for_single_config()

    projects = load_projects_from_configpath(filepath, project_name)

    for key, project in projects.items():
        try:
            get_console().print(
                f"-------------- Generating project: {key} --------------"
            )

            modules, schema = generate_modules(project)

            write_modules(modules, overwrite_path or project.extensions.turms.out_dir)

            if project.extensions.turms.dump_schema:
                write_schema_to_file(
                    schema,
                    project.extensions.turms.out_dir,
                    project.extensions.turms.schema_name,
                    raw_dsl=load_raw_dsl_from_schema_type(project.schema_url),
                )

            if project.extensions.turms.dump_configuration:
                write_project(
                    project,
                    project.extensions.turms.out_dir,
                    project.extensions.turms.configuration_name,
                )

            get_console().print("Sucessfull!! :right-facing_fist::left-facing_fist:")
        except Exception as e:
            get_console().print(
                "-------- ERROR FOR PROJECT: " + key.upper() + " --------"
            )
            get_console().print_exception()
            if strict:
                raise GenerationError from e


def instantiate(module_path: str, **kwargs: Any) -> Any:  # noqa: ANN401 - an instance of the class a dotted path names
    """Instantiate A class from a file.

    Needs to conform to `path.to.module.ClassName`

    Args:
        module_path (str): The class path you would like to instatiate

    Returns:
        object: The instatiated class.
    """
    return import_string(module_path)(**kwargs)


def is_url(url: str) -> bool:
    return url.startswith("http") or url.startswith("https")


def load_raw_dsl_from_schema_type(schema: SchemaType) -> str | None:
    """Returns the SDL exactly as the source served it, or None.

    Mirrors the branches of :func:`build_schema_from_schema_type`, but keeps the
    raw string instead of building a schema from it. ``None`` means the source
    could only be read through introspection, which carries no custom directive
    applications anyway -- the caller then has nothing better than
    ``print_schema``.
    """
    try:
        if isinstance(schema, dict):
            return "\n".join(
                load_dsl_from_url(key, value.headers) for key, value in schema.items()
            )

        if isinstance(schema, list):
            if len(schema) == 1:
                return load_raw_dsl_from_schema_type(schema[0])

            substrings = []
            for item in schema:
                if isinstance(item, dict):
                    for key, value in item.items():
                        substrings.append(load_dsl_from_url(key, value.headers))
                elif isinstance(item, str):
                    substrings.append(
                        load_dsl_from_url(item)
                        if is_url(item)
                        else load_dsl_from_glob(item)
                    )
            return "\n".join(substrings) if substrings else None

        if isinstance(schema, str):
            return (
                load_dsl_from_url(schema)
                if is_url(schema)
                else load_dsl_from_glob(schema)
            )
    except Exception:
        # An introspection-only endpoint (or an unreadable glob) is not an error
        # here; the caller falls back to print_schema.
        return None

    return None


def build_schema_from_schema_type(
    schema: SchemaType, allow_introspection: bool = False
) -> GraphQLSchema:
    """Builds a schema from a project

    Args:
        project (GraphQLProject): The project

    Returns:
        GraphQLSchema: The schema
    """
    if isinstance(schema, dict):
        if len(schema.values()) == 1:
            key, value = list(schema.items())[0]
            try:
                dsl_string = load_dsl_from_url(key, value.headers)
                return build_ast_schema(parse(dsl_string))
            except Exception as e:
                if allow_introspection:
                    intropection = load_introspection_from_url(key, value.headers)
                    return build_client_schema(intropection)
                raise e
        else:
            # Multiple schemas, now we only support dsl
            dsl_subschemas = []

            for key, value in schema.items():
                dsl_subschemas.append(load_dsl_from_url(key, value.headers))

            return build_ast_schema(parse("\n".join(dsl_subschemas)))

    if isinstance(schema, list):
        if len(schema) == 1:
            # Only one schema, probably because of aesthetic reasons
            return build_schema_from_schema_type(
                schema[0], allow_introspection=allow_introspection
            )

        else:
            dsl_subschemas = []

            for item in schema:
                if isinstance(item, dict):
                    for key, value in item.items():
                        dsl_subschemas.append(load_dsl_from_url(key, value.headers))
                elif is_url(str(item)):
                    dsl_subschemas.append(load_dsl_from_url(item))
                else:
                    dsl_subschemas.append(load_dsl_from_glob(str(item)))

            return build_ast_schema(parse("\n".join(dsl_subschemas)))

    if is_url(schema):
        try:
            dsl_string = load_dsl_from_url(schema)
            return build_ast_schema(
                parse(dsl_string), assume_valid_sdl=True, assume_valid=True
            )
        except Exception as e:
            if allow_introspection:
                intropection = load_introspection_from_url(schema)
                return build_client_schema(intropection)
            raise e

    if isinstance(schema, str):
        try:
            dsl_string = load_dsl_from_glob(schema)
            return build_ast_schema(
                parse(dsl_string), assume_valid_sdl=True, assume_valid=True
            )
        except Exception as e:
            if allow_introspection:
                intropection = load_introspection_from_glob(schema)
                return build_client_schema(intropection)
            raise e

    raise GenerationError("Could not build schema with type " + str(type(schema)))


def generate(
    project: GraphQLProject, log: LogFunction | None = None
) -> tuple[str, GraphQLSchema]:
    """Generates the code of ``generated_name``.

    With ``split`` that is one of several modules: see :func:`generate_modules`.
    """
    modules, schema = generate_modules(project, log=log)
    return modules[project.extensions.turms.generated_name], schema


@contextmanager
def _collection_paused() -> Iterator[None]:
    """Without garbage collection: a run keeps what it builds, so scanning it is lost time."""
    enabled = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if enabled:
            gc.enable()


@_collection_paused()
def generate_modules(
    project: GraphQLProject, log: LogFunction | None = None
) -> tuple[dict[str, str], GraphQLSchema]:
    """Genrates the code according to the configugration

    The code is generated in the following order:
        1. Introspect the schema (either url or locally)
        2. Generate the of grapqhl.ast from this schema
        3. Instantiate all plugins/parsers/stylers
        4. Generate the ast from the ast through the plugins and stylers
        5. Parse the Ast with the parsers
        6. Generate the code from the ast through ast.unparse
        7. Process the code string through the processors

    Args:
        project (GraphQLConfig): The configuraion for the generation

    Returns:
        dict[str, str]: The generated code, by file name
    """
    if not log:
        log = print_logger

    gen_config = project.extensions.turms

    schema = build_schema_from_schema_type(
        project.schema_url,
        allow_introspection=project.extensions.turms.allow_introspection,
    )

    gen_config.documents = gen_config.documents or project.documents

    def load(kind: str, configs: Sequence[ConfigProxy]) -> list[Any]:
        loaded = []
        for entry in configs:
            loaded.append(instantiate(entry.type, config=entry.model_dump(), log=log))
            if gen_config.verbose:
                get_console().print(f"Using {kind} {loaded[-1]}")
        return loaded

    parsers = load("Parser", gen_config.parsers)
    plugins = load("Plugin", gen_config.plugins)
    stylers = load("Styler", gen_config.stylers)
    processors = load("Processor", gen_config.processors)

    code = generate_module_code(
        gen_config,
        schema,
        plugins=plugins,
        stylers=stylers,
        parsers=parsers,
        processors=processors,
        log=log,
    )

    return code, schema


def _number_lines(statements: Sequence[ast.AST]) -> None:
    """Give each statement the line ``ast.unparse`` asks for; expressions need none."""
    for node in statements:
        if isinstance(node, (list, tuple)):
            _number_lines(node)
        elif isinstance(node, ast.stmt):
            if not hasattr(node, "lineno"):
                node.lineno = 1
            for field in ("body", "orelse", "finalbody"):
                _number_lines(getattr(node, field, ()))


def parse_asts_to_string(generated_ast: Sequence[ast.AST]) -> str:
    _number_lines(generated_ast)
    module = ast.Module(body=cast(list[ast.stmt], generated_ast), type_ignores=[])
    return ast.unparse(module)


def defer_models(tree: Sequence[ast.AST], registry: ClassRegistry) -> set[str]:
    """Swap ``BaseModel`` for a base that builds a model on its first use.

    Returns:
        The classes that are now deferred, also by a base that is.
    """
    deferred: set[str] = set()
    for root in tree:
        for node in ast.walk(root):
            if not isinstance(node, ast.ClassDef):
                continue
            for base in node.bases:
                if not isinstance(base, ast.Name):
                    continue
                if base.id == "BaseModel":
                    base.id = "_DeferredModel"
                    deferred.add("_DeferredModel")
                if base.id in deferred:
                    deferred.add(node.name)
    if deferred:
        registry.register_import("pydantic.BaseModel")
        registry.register_import("pydantic.ConfigDict")
        for name in (
            "collections.abc.Mapping",
            "pydantic",
            "pydantic_core",
            "threading",
        ):
            registry.register_import(name)
        if not registry.config.use_union_operator:
            registry.register_import("typing.Optional")
        registry.register_builtin("_DeferredModel")
    elif "defer_build" in registry.config.model_fields_set:
        registry.warn(
            "defer_build changes nothing: no generated class has BaseModel as a base. "
            "Set it in the model_config of the bases you configured."
        )
    return deferred


def generate_ast(
    config: GeneratorConfig,
    schema: GraphQLSchema,
    plugins: list[Plugin] | None = None,
    stylers: list[Styler] | None = None,
    skip_forwards: bool = False,
    log: LogFunction = print_logger,
) -> list[ast.AST]:
    """Generates the ast from the schema

    Args:
        config (GeneratorConfig): The generaion Config (turms section)
        schema (GraphQLSchema): The schema to generate the ast from
        plugins (List[Plugins], optional): The plugins to use. Defaults to [].
        stylers (List[Styler], optional): The plugins to use. Defaults to [].

    Raises:
        GenerationError: Errors involving the generation of the ast

    Returns:
        List[ast.AST]: The generated ast (as list, not as module)
    """

    plugins = plugins or []
    stylers = stylers or []

    global_tree = []
    registry = ClassRegistry(config, stylers, log)
    # Before any plugin: a type another project owns must already resolve the
    # first time anything references it. See ClassRegistry.seed_external.
    registry.seed_external(schema)
    # Also before any plugin: every class generated for a type is stamped as it is built.
    registry.seed_class_fields(schema)

    # A plugin that generates no models has other names to keep free
    if all(getattr(plugin, "models", True) for plugin in plugins):
        registry.reserve_classes(MODULE_NAMES)
        registry.reserve_classes(
            path.rpartition(".")[2]
            for path in config.scalar_definitions.values()
            if "." in path
        )

    for plugin in plugins:
        try:
            forward = set(registry.forward_references)
            generated = plugin.generate_ast(schema, config, registry)
            if not getattr(plugin, "models", True):
                registry.forward_references = forward  # only a model is rebuilt
            else:
                inputs = set(registry.inputtype_class_map.values())
                for node in generated:
                    if isinstance(node, ast.ClassDef):
                        settle_class(node, registry, split=node.name in inputs)
            # duck-typed plugins may not say
            assign_module(generated, getattr(plugin, "module", None))
            global_tree += generated
        except Exception as e:
            raise GenerationError(
                f"{plugin.__class__.__name__} failed!\n {str(e)}"
            ) from e

    for plugin in plugins:
        finalize = getattr(plugin, "finalize", None)  # duck-typed plugins may lack it
        if finalize:
            finalize(config, registry)

    deferred = defer_models(global_tree, registry) if config.defer_build else set()

    # The builtins first: one may need an import of its own
    builtins = registry.generate_builtins()
    assign_module(builtins, BASE_MODULE)
    texts = registry.generate_fragment_texts()
    assign_module(texts, DOCUMENTS_MODULE)
    global_tree = registry.generate_imports() + builtins + texts + global_tree
    # A rebuild builds at once; a deferred model finds what it names on its first use
    if not skip_forwards:
        global_tree += registry.generate_forward_refs(deferred)

    return global_tree


def parse_ast(
    config: GeneratorConfig,
    ast: list[ast.AST],
    parsers: list[Parser] | None = None,
    log: LogFunction = print_logger,
) -> list[ast.AST]:
    """Parses the ast with the plugins

    Args:
        ast (List[ast.AST]): The ast to parse
        plugins (Optional[List[Plugin]], optional): The plugins to use. Defaults to [].
        stylers (Optional[List[Styler]], optional): The plugins to use. Defaults to [].

    Raises:
        GenerationError: Errors involving the generation of the ast

    Returns:
        List[ast.AST]: The parsed ast (as list, not as module)
    """

    parsers = parsers or []

    for parser in parsers:
        try:
            ast = parser.parse_ast(ast)
        except Exception as e:
            raise GenerationError(
                f"{parser.__class__.__name__} failed!\n {str(e)}"
            ) from e

    return ast


def process_code(
    config: GeneratorConfig,
    code: str,
    processors: list[Processor] | None = None,
    log: LogFunction = print_logger,
) -> str:
    """The code after every processor, each given what the one before returned."""

    processors = processors or []

    for processor in processors:
        try:
            code = processor.run(code, config)
        except Exception as e:
            raise GenerationError(
                f"{processor.__class__.__name__} failed!\n {str(e)}"
            ) from e

    return code


def generate_code(
    config: GeneratorConfig,
    schema: GraphQLSchema,
    plugins: list[Plugin] | None = None,
    stylers: list[Styler] | None = None,
    parsers: list[Parser] | None = None,
    processors: list[Processor] | None = None,
    log: LogFunction = print_logger,
) -> str:
    """The code of ``generated_name`` (see :func:`generate_module_code`)."""
    modules = generate_module_code(
        config,
        schema,
        plugins=plugins,
        stylers=stylers,
        parsers=parsers,
        processors=processors,
        log=log,
    )
    return modules[config.generated_name]


def generate_module_code(
    config: GeneratorConfig,
    schema: GraphQLSchema,
    plugins: list[Plugin] | None = None,
    stylers: list[Styler] | None = None,
    parsers: list[Parser] | None = None,
    processors: list[Processor] | None = None,
    log: LogFunction = print_logger,
) -> dict[str, str]:
    """The code by file path: ``generated_name`` alone, or what ``split`` adds to it."""
    if config.split and any(
        p.type == "turms.processors.merge.MergeProcessor" for p in config.processors
    ):
        raise GenerationError(
            "`split` writes several modules and the MergeProcessor merges into one: "
            "use one of them."
        )

    generated_ast = generate_ast(
        config,
        schema,
        plugins=plugins,
        stylers=stylers,
        skip_forwards=config.skip_forwards,
        log=log,
    )

    parsed_ast = parse_ast(config, generated_ast, parsers=parsers, log=log)

    stem, extension = os.path.splitext(config.generated_name)
    trees = (
        split_tree(parsed_ast, stem, lazy=config.lazy)
        if config.split
        else {stem: parsed_ast}
    )

    modules = {}
    for name, tree in trees.items():
        if flow_steps(tree) > FLOW_LIMIT:
            log(
                f"{name}{extension} is larger than what pyright follows in one module: "
                "it will take the enums imported from it for plain strings. "
                + (
                    "Select less, or split it into several projects."
                    if config.split
                    else "Set `split: true` to write it as several modules."
                ),
                level="WARNING",
            )
        code = parse_asts_to_string(tree)
        modules[name + extension] = process_code(
            config, code, processors=processors, log=log
        )

    return modules
