# CHANGELOG


## v3.4.3 (2026-12-28)

### Bug Fixes

- None is refused where the schema is not nullable
  ([`5129a90`](https://github.com/jhnnsrs/turms/commit/5129a90ad885ceae4e7f5aedf63a17be7673cf5c))

A non-null field with a default may be left out, and was therefore typed as nullable: a None went
  out as a null, which the server refuses. It is now a validation error that names the field, for
  inputs and for the arguments of an operation, and a type checker refuses it with typed_init. What
  is left out still reads as None.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>


## v3.4.2 (2026-12-25)

### Bug Fixes

- A field of a @oneOf input has no default in strawberry
  ([`3108752`](https://github.com/jhnnsrs/turms/commit/3108752fd7f978ce70698b085d73c328f532bd4f))

Newer versions of strawberry refuse one. What is not given is `strawberry.UNSET`.

Co-Authored-By: Claude Code <noreply@anthropic.com>

### Testing

- Run the generated code on every python it can be for
  ([`6572d24`](https://github.com/jhnnsrs/turms/commit/6572d2456f730989225ff3b4bd23acddca187db4))

Co-Authored-By: Claude Code <noreply@anthropic.com>


## v3.4.1 (2026-12-25)

### Performance Improvements

- A model built on its first use shares the models it nests
  ([`51cc97d`](https://github.com/jhnnsrs/turms/commit/51cc97d301115de051fe3c76b52b421d966a80e9))

Pydantic copied each nested model that was not built yet into every model around it.

Co-Authored-By: Claude Code <noreply@anthropic.com>


## v3.4.0 (2026-12-24)

### Bug Fixes

- A client that restates a generated attribute can be generated again
  ([`28a8ed9`](https://github.com/jhnnsrs/turms/commit/28a8ed969e59f53082b1b9a32eef84e0699d42c4))

Co-Authored-By: Claude Code <noreply@anthropic.com>

- A client that wraps a generated method can be generated again
  ([`cef64cb`](https://github.com/jhnnsrs/turms/commit/cef64cb283ee560ecd3c80221db93e8c3adb697f))

A method that calls the generated one through `super()` hides it on purpose, so its name is not
  reserved. One that only happens to be called the same still is.

Co-Authored-By: Claude Code <noreply@anthropic.com>

- A nullable union stays nullable with one selection
  ([`7816148`](https://github.com/jhnnsrs/turms/commit/78161480c1a38b9190d165621b0f7ace59c32bea))

A nullable field of a union lost its `| None` when only one fragment was spread on it, so the
  server's null failed validation. A union nothing is selected of is now named instead of ending in
  an IndexError, and a fragment on a union can spread a fragment on one of its members or on an
  interface, under the name its class has.

Co-Authored-By: Claude Code <noreply@anthropic.com>

- Let a name of the schema be any name GraphQL allows
  ([`02f2465`](https://github.com/jhnnsrs/turms/commit/02f2465d33e87d49b6eb5d7434ae999998fca8ab))

A field, variable, enum member, type or operation that hides what its class or module needs, or
  another one after styling, gets a different python name and keeps its GraphQL name as the alias:
  _id, int, model_config, None, fooBar beside foo_bar. Input fields with an underscore in front were
  dropped without a word. Object, list and null defaults of variables no longer stop the functions
  plugin.

Co-Authored-By: Claude Code <noreply@anthropic.com>

- Read all that a valid document selects
  ([`c016348`](https://github.com/jhnnsrs/turms/commit/c016348f6e4e94a4683fb14ca04de19f43e5d0e3))

What is selected of one field in several places is merged, as GraphQL answers it. Inline fragments
  may be nested, have no type, or name an interface or a union, and any fragment may be spread where
  its type overlaps, also on the root. An aliased __typename is a field, a union has a class for the
  members nothing is selected of, and two nested classes no longer share a name.

Co-Authored-By: Claude Code <noreply@anthropic.com>

- The catch-all keeps what a spread fragment asks of the interface
  ([`1d25a49`](https://github.com/jhnnsrs/turms/commit/1d25a49cbe822a661b93c51ff1590918a21b4b9e))

A member of an interface the schema did not know yet is read into the catch-all class. That class
  had only the fields selected directly, not those of a fragment spread on the interface, so they
  were dropped without a word.

Co-Authored-By: Claude Code <noreply@anthropic.com>

- The Meta of a fragment is one of the fragment it spreads
  ([`5f2b71a`](https://github.com/jhnnsrs/turms/commit/5f2b71ac57a3b58079dced7de5cf2b65c374eaf4))

A nested class of the same name overrides the inherited one, which a type checker only accepts of a
  subclass.

Co-Authored-By: Claude Code <noreply@anthropic.com>

### Features

- A shorthand for a member of an input union
  ([`93a8dad`](https://github.com/jhnnsrs/turms/commit/93a8dad9d417b6632a8115a6f79485041e5a2b86))

`union_coercions` names the function that turns it into one. The tag chooses the member, so a
  validator of the member's own never saw a plain value.

Co-Authored-By: Claude Code <noreply@anthropic.com>

- Build models on their first use by default (defer_build)
  ([`1bd3992`](https://github.com/jhnnsrs/turms/commit/1bd39928304c510a91da793b41ae223e20fb34cf))

mikro imports in 0.83 instead of 1.55 s, elektro, fluss and kraph 21 to 24% faster. Classes with a
  base other than BaseModel are rebuilt at import as before.

Co-Authored-By: Claude Code <noreply@anthropic.com>

- Clients made of groups of operations
  ([`6d9f154`](https://github.com/jhnnsrs/turms/commit/6d9f154441abae07da8f26ae4b8bd127927983fb))

`group_by` on the client plugin takes an operation collector and makes one mixin per group of
  operations, e.g. per scope a root field needs. `client_class` is all of them, with the methods it
  had, and `clients` lists further ones by the values they hold, so an app can use a client that
  only reads and asks for no more. Class fields such as `__scopes__` are stamped on each class over
  its own operations.

A client class named like another generated class is now refused; the last one won.

Co-Authored-By: Claude Code <noreply@anthropic.com>

- Serve any schema the spec allows from the strawberry plugin
  ([`1e4e2b8`](https://github.com/jhnnsrs/turms/commit/1e4e2b8854d2c2991fcdb9248ed823e1a435c158))

Names, defaults and directives of the schema no longer break the generated code. The new option
  `exact` keeps names, `ID`, unions and descriptions as they are written.

Co-Authored-By: Claude Code <noreply@anthropic.com>

- Smaller generated code, and models built on first use
  ([`d49a539`](https://github.com/jhnnsrs/turms/commit/d49a539f4f6e4bd07a004012b4b1ac1a48d5043c))

Each fragment's text is written once and documents are joined from them, functions and input
  factories drop UNSET in one shared helper instead of an `if` per argument, and a type's
  description is no longer repeated on every class generated for it. Over ten clients the code is 13
  to 46% smaller (mikro 3744 -> 2794 KB), with the same names, signatures, documents and payloads.

`defer_build: true` builds a model on its first use instead of at import: importing mikro takes 1.4
  s instead of 2.2 s. It is off by default. With `split`, the fragment texts go to a module of their
  own, `schema_documents.py`.

Fixes on the way: - a fragment whose name starts with another's (`Vec`, `Vec3`) got the wrong text
  or failed generation - a file ending in a comment without a line break swallowed the next file's
  first line - a list of schemas with headers on one of them failed - the return type of an aliased
  field was named wrongly in the documentation

Co-Authored-By: Claude Code <noreply@anthropic.com>

- Split code by what uses it, and load it on demand
  ([`5c87bfb`](https://github.com/jhnnsrs/turms/commit/5c87bfbafbe70dd33048cc40b1c1794f11c3422e))

`split` writes a class with the one operation or fragment that uses it, and gives what several use a
  module of its own, in a package beside the generated file. Classes that need each other share a
  module, so no imports go in a circle. A class generated twice word for word is written once.

`lazy` has the generated file load each of those modules when something of it is first used. Type
  checkers read plain imports.

Co-Authored-By: Claude Code <noreply@anthropic.com>

- Split the generated code into several modules
  ([`8ea4558`](https://github.com/jhnnsrs/turms/commit/8ea4558080235099a395bc864010b046b6583983))

Pyright follows a module only up to a size, and a class body counts towards it. Past that it says
  nothing and takes every enum imported from the module for a plain string. turms now warns when the
  generated code is that large, and `split: true` writes enums, inputs, fragments and operations
  each to a module of their own, which the generated file imports and exports.

Co-Authored-By: Claude Code <noreply@anthropic.com>

### Performance Improvements

- Generate five times faster
  ([`8cc91b6`](https://github.com/jhnnsrs/turms/commit/8cc91b6f97344c8b0604bd908bbe54ab77fbdeed))

Documents are parsed and checked once per schema instead of once per plugin, a documentation comment
  is found by the line of its token, and garbage collection waits until a run is over. A blank line
  now ends the comment above an operation with every version of graphql-core, not only with 3.3.2.

Co-Authored-By: Claude Code <noreply@anthropic.com>

### Refactoring

- Annotations are built in one place each
  ([`069c88b`](https://github.com/jhnnsrs/turms/commit/069c88b18c03f6731b58a7235d751be4d469f737))

A required list a function returns keeps its list: its type was unwrapped twice.

Co-Authored-By: Claude Code <noreply@anthropic.com>

- One function for each kind of GraphQL type
  ([`fd42cde`](https://github.com/jhnnsrs/turms/commit/fd42cde09e87b728192c31288d1955d2087b2418))

What is selected of an interface was sorted out twice, an input class was built by two copies of the
  same code and a call by four. The annotations, classes and fields are now put together by
  turms.nodes, and what a selection needs travels as a Scope.

The generated code is the same, but for a needless `pass` before a model_config.

Co-Authored-By: Claude Code <noreply@anthropic.com>

- Write modern annotations directly, and one function per strawberry class
  ([`4e56b70`](https://github.com/jhnnsrs/turms/commit/4e56b7039ed66137cb11545b0f0161614e71c5c2))

The pass that rewrote every annotation afterwards is gone, and the strawberry plugin builds its
  annotations, fields and decorators with the same helpers.

Co-Authored-By: Claude Code <noreply@anthropic.com>

### Testing

- A generated query derives from the deferred base
  ([`e5566a0`](https://github.com/jhnnsrs/turms/commit/e5566a0b16bc4f5e3ce39552ba38d4bf8f7f6a4f))

Co-Authored-By: Claude Code <noreply@anthropic.com>


## v3.3.0 (2026-12-22)

### Features

- Input constructors a type checker accepts shorthands in
  ([`9444277`](https://github.com/jhnnsrs/turms/commit/9444277a134fa25b8c34f5547f850f6c0605ece7))

`typed_init` on the inputs plugin gives each input a constructor signature that only type checkers
  see: lists take any iterable, and the coercible maps apply, with `coercible_fields` for a single
  field. The fields keep their exact types.

Co-Authored-By: Claude Code <noreply@anthropic.com>


## v3.2.1 (2026-12-22)

### Bug Fixes

- Generate the inputs only a union's member names
  ([`9cf6ee6`](https://github.com/jhnnsrs/turms/commit/9cf6ee640b7385f41b31e71ec65ed76c8d725914))

Pruning unreferenced inputs walked the flat input and not its `@unionElementOf` members, so a type a
  member narrows a field to was left out and the module failed on import.

Co-Authored-By: Claude Code <noreply@anthropic.com>

### Code Style

- Ruff format, and examples import what their own projects install
  ([`80daee4`](https://github.com/jhnnsrs/turms/commit/80daee46ed7741b374d675526383979df19b8a91))

The examples are projects of their own (rath, gql): their imports cannot resolve in turms'
  environment, so missing imports are not reported under examples/, and the baseline drops the
  entries that only held them.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>

- Sort the inline-gql example's imports
  ([`2cc3334`](https://github.com/jhnnsrs/turms/commit/2cc3334b2edaedc117fba40babda5e49553a3e42))

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>

- The union's name is read as a string
  ([`fa45d16`](https://github.com/jhnnsrs/turms/commit/fa45d16b01b1d402df7c20fe635da13e4b447ee6))

Co-Authored-By: Claude Code <noreply@anthropic.com>


## v3.2.0 (2026-12-15)

### Features

- Inline gql("...") documents typed per string literal
  ([`8c33721`](https://github.com/jhnnsrs/turms/commit/8c33721bea0cb61b0a04cc594a184407f49aec71))

GqlPlugin generates a gql function with one Literal overload per string found under the new
  gql_sources glob, returning the class generated for it. Strings are read statically (ast) and
  attributed to the project whose generated module their gql is imported from. They join the
  documents every plugin reads; client and funcs plugins leave them out. turms watch also watches
  .py files and regenerates only when the strings change. A gql user that the generated module
  imports is refused as a circular import, via a new no-op Plugin.finalize hook. Additive: nothing
  changes without gql_sources.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>


## v3.1.0 (2026-11-23)

### Features

- Generated code meets the arkitekt Python standard
  ([`5abc449`](https://github.com/jhnnsrs/turms/commit/5abc44926ddb4190d7e5389aeb13ca581c731ae0))

A project on the standard (every argument and return annotated, no Any, collections.abc, sorted and
  used imports) runs turms with RuffProcessor(fix: true). ruff fixes what it can and fails on the
  rest, so everything turms emits that ruff cannot fix has to be right already:

- The generated builtins are annotated: GraphQLDefault(value: object), Deprecated(reason: str |
  None), UnsetType.__new__/__repr__/__bool__ and its _instance (no Self: the class name, quoted).
  They are now authored as source like the markers. Deprecated quotes `str | None` where the target
  python predates PEP 604. - The discriminator's model_post_init is `(self, context: object, /) ->
  None`. pydantic declares the context Any, but a generated module cannot carry a noqa (comments do
  not survive the AST), and object is the widest honest type for an argument the override never
  reads. - The @oneOf wire serializer takes the member union and a SerializerFunctionWrapHandler and
  returns dict[str, object]. - Iterator, AsyncIterator, Iterable (funcs, client) and AsyncGenerator
  (strawberry) come from collections.abc. - EnumsPlugin imports Enum only when it emits an enum; a
  builtin introspection enum (__TypeKind) now imports it itself (it was undefined).

tests/test_generated_standard.py generates client, funcs, oneOf, discriminated-input and strawberry
  modules, runs them through RuffProcessor(fix, format) under this repo's copy of the standard and
  lints and format-checks the result (fails on the previous turms, passes now). No snapshot changed:
  none covers the builtins, the imports or the iterators. The tests that asserted an Enum import for
  schemas without an enum now assert the import follows the enums.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>

Claude-Session: https://claude.ai/code/session_011cg5eFTPpZkvu6HSjH3Bwp


## v3.0.2 (2026-11-23)

### Bug Fixes

- Every argument and return annotated, no Any; bugbear findings fixed
  ([`8a8ba61`](https://github.com/jhnnsrs/turms/commit/8a8ba6157a80ad1482eba7be8a1c7f2d1036a13a))

The rest of the arkitekt standard by hand, across the package, the tests and the hand-written
  examples (generated code stays excluded).

Package: the AST builders return the ast node types they build (ast.expr, ast.Subscript,
  list[ast.AST], ...), stylers and processors take and return str, the CLI commands take the
  projects dict with_projects injects (its own signature is now Callable[..., None], which it always
  was), and reference_object / reference_interface return Name | Constant / Constant. The
  before-validators of the plugin configs take and return object. The runtime type aliases
  (ParsedValue, BoundType, ExtraOptions, SchemaField, SchemaType) are TypeAliases spelled with |.
  import_class, import_string and instantiate keep Any for what a dotted path names, with a noqa
  saying so. The rich log closure binds its tree per project, retry/lookup failures raise from their
  cause, unused loop variables are underscored; replace_iteratively keeps its public [] default
  (only read) under a noqa, and stream_changes keeps its loop rather than yield from.

Tests: fixtures, parametrized values and helpers typed; two tests expect pydantic's ValidationError
  instead of any Exception; a glob variant of test_build_multiple_files was shadowed by its namesake
  and never ran: it is renamed and runs (and passes). No behaviour change: the suite passes (323
  passed; 3.10 without network tests: 295 passed, 2 skipped).

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>

### Code Style

- Adopt the arkitekt Python standard (ruff format, safe fixes)
  ([`a29891d`](https://github.com/jhnnsrs/turms/commit/a29891d4a109280fcb7b080f57f81fdbd9c2f58b))

ruff.shared.toml / pyright.shared.json synced from arkitektio/.github; the repo's own settings go to
  ruff.toml / pyrightconfig.json, which exclude the generated code (turms output in the examples,
  the merge fixtures and the strawberry snapshots); the dev dependencies move from [tool.uv] to the
  dev group, where ruff and basedpyright are pinned; a new quality.yaml calls the shared
  python-quality workflow. The code (and the Python in the docs) is reformatted (line length 88, as
  Black) and ruff's safe fixes applied (import order, modern annotations). The pydantic-basic
  example had a stray closing parenthesis, a syntax error ruff cannot format around; it is gone. The
  RuffProcessor tests run ruff in a temporary directory: ruff reads the ruff.toml of where it runs,
  and the repo's own is not what they test. No behaviour change: the suite passes as before (322
  passed).

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>

### Continuous Integration

- The shared quality workflow, required, with a type-check baseline
  ([`89a4a2c`](https://github.com/jhnnsrs/turms/commit/89a4a2c98872b2c7da4e39af8479a81807f59180))

.basedpyright/baseline.json holds the 853 errors (and 1 warning) the repo had when it adopted the
  standard (871 before it; most are list[ast.AST] passed where the ast constructors want
  list[stmt]/list[expr], and raw values the tests hand pydantic to validate): CI fails on any other.
  .git-blame-ignore-revs lists the formatting-only commit.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>


## v3.0.1 (2026-10-28)

### Bug Fixes

- An expanded input field with a default is an optional parameter
  ([`a2dd787`](https://github.com/jhnnsrs/turms/commit/a2dd7876c793ea1d20a555367a86156a7830c4ff))

A non-null input field with a default (`allowMesh: Boolean! = false`) may be left out: the server
  applies the default. The funcs and client plugins made it a required positional parameter, so a
  server adding such a field broke every caller. It is now an UNSET keyword parameter, and it isn't
  sent unless the caller gives it. The inputs plugin already treated it this way.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>


## v3.0.0 (2026-10-28)

### Chores

- Lock 2.3.0
  ([`502d063`](https://github.com/jhnnsrs/turms/commit/502d063ba5016fc9708c84df8d8e45e499ea185b))

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>

### Features

- Class fields: a name, a kind, a collector and a combine
  ([`715ee19`](https://github.com/jhnnsrs/turms/commit/715ee197783e7ce0e00ca33fb4e3ccdd752839bb))

A class variable of a generated class is now declared as a policy. It has a `name` and a `kind`
  (inferred when unset), a `collector` that gathers values, and a `combine` that reduces them
  (`first`, `all`, `ordered`, `union`, `intersection`, or a dotted path).

It is used in two places: - `class_fields` stamps every class generated for a GraphQL type, with
  collectors that read a type (`type_directive`). - `ClientPlugin.client_fields` stamps the
  generated client class, with collectors that read an operation (`root_field_directive`,
  `operation_directive`). For example, the scopes every root field the client selects needs.
  `required` fails generation on a selected field that names none.

A collector can be your own, given as a dotted path. Collectors that read the schema's directives
  still refuse an introspected schema, an undeclared directive or an unknown argument
  (`directive_definition`).

BREAKING CHANGE: `directive_class_vars` is replaced by `class_fields`. `{directive, argument,
  attribute}` becomes `{name: attribute, collector: {type: type_directive, directive, argument}}`,
  with the same

output. The `ScopesPlugin` is gone: use `client_fields`.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>

- Scopesplugin gathers the scopes a client's operations need
  ([`1307e8a`](https://github.com/jhnnsrs/turms/commit/1307e8aa531bf90ddc2dbaeb3960f63456ed920f))

It reads `@auth(required_scopes: ...)` (the directive and arguments are configurable) off the root
  fields every operation of the project selects, including through fragments on the root type, and
  emits them as one module-level `SCOPES: List[str]`. A schema that doesn't declare the directive,
  or that came from introspection and so carries no applications, is refused rather than producing
  an empty list.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>

### Breaking Changes

- `directive_class_vars` is replaced by `class_fields`. `{directive, argument, attribute}` becomes
  `{name: attribute, collector: {type: type_directive, directive, argument}}`, with the same


## v2.3.0 (2026-10-19)

### Build System

- **deps**: Lock graphql-core 3.3.0
  ([`643c777`](https://github.com/jhnnsrs/turms/commit/643c77757e7d09276d79d6fc5b3848f5e7c987de))

The floor stays >=3.2.0: schema_lookup keeps the 3.2/3.3 shims. Under 3.3, print_ast writes object
  literals with inner spaces (`{ search: $search }`), so a client regenerated with it re-spaces its
  stored documents; they are semantically identical.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>

### Chores

- The lockfile names turms 2.2.1
  ([`011b96b`](https://github.com/jhnnsrs/turms/commit/011b96befa6bcd79cf457713e449bac1f1143251))

Co-Authored-By: Claude Opus 5.5 (1M context) <noreply@anthropic.com>

### Features

- Directive_class_vars stamps a type's directive applications onto every class generated for it
  ([`3bae587`](https://github.com/jhnnsrs/turms/commit/3bae587bfee4bd0a3f00f3fb2ad2a16d6625129e))

`type Dataset @identified(by: "@x/dataset")` with the rule {directive: identified, argument: by,
  attribute: __identifier__} gives `__identifier__: ClassVar[Literal["@x/dataset"]]` on the
  fragment, on every nested selection of the type (a class of its own, not a subclass of the
  fragment), on inline fragments, interface implementations, objects and inputs. A single string,
  integer, boolean or enum value is typed as its Literal, so a Protocol can tell the types apart; a
  repeatable directive gives a tuple, a rule without an argument a True marker.

It fails closed: a directive or argument the schema does not declare, a stamp named like a field, a
  type generated as no class (union, enum, scalar, @oneOf input, @unionElementOf placeholder) and an
  introspected schema, whose directive applications are invisible, are errors.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>


## v2.2.1 (2026-09-30)

### Bug Fixes

- Work against graphql-core 3.3
  ([`f3cd0af`](https://github.com/jhnnsrs/turms/commit/f3cd0af412813aa4ddf2cce31b08878ee9e44373))

3.3 removed get_field_def and get_operation_root_type and moved defaults from default_value to
  default. turms.schema_lookup provides versions that work on 3.2 and 3.3, and optional AST lists
  are treated as empty.

Co-Authored-By: Claude Opus 5.5 (1M context) <noreply@anthropic.com>


## v2.2.0 (2026-09-29)

### Features

- **external_modules**: A module without include takes what explicit includes leave
  ([`7e563fd`](https://github.com/jhnnsrs/turms/commit/7e563fd33cf03c2cfdbada088f0d4363903be2d1))

Modules that name their types claim them first, so a catch-all module (the project's own protocol
  module) and a partial one (a spec package) can split one kind between them. Two explicit claims on
  one name still collide.

Co-Authored-By: Claude Opus 5.5 (1M context) <noreply@anthropic.com>

- **external_modules**: Take part of a schema's vocabulary with `include`
  ([`ef9840a`](https://github.com/jhnnsrs/turms/commit/ef9840a23c6b389d8f691f2673dd4c4448ed61d6))

An external module used to claim every enum and input of its kinds, so a package could not own some
  of the vocabulary while the project generated the rest. `include` names the types it provides; an
  included name the schema lacks is an error rather than a silent fallback to generating it.

The @unionElementOf pre-pass also generated external members (raising in generate_inputtype), and a
  union alias on one side with members on the other produced bare, unimported names. A union and its
  members must now come from the same place, and a split is a clear error.

Co-Authored-By: Claude Opus 5.5 (1M context) <noreply@anthropic.com>


## v2.1.2 (2026-09-22)

### Bug Fixes

- **funcs**: Type argument buffers as object and stop them being shadowed
  ([`654be27`](https://github.com/jhnnsrs/turms/commit/654be277cab8a3a14437f75259e1fa90ff55e213))

The generated argument-assembly dicts were `Dict[str, Any]`, which bought no checking and disabled
  what there was. They are write-only buffers whose values come from the enclosing function's
  already-typed parameters, so `Dict[str, builtins.object]` is both accurate and still assignable to
  a `Mapping[str, Any]` parameter.

`builtins.object` rather than a bare `object`, because a schema may name a field `object` -- kraph's
  `assertStructure` does -- which makes it a parameter of the generated function and captures the
  annotation. Qualifying it is the only spelling no field name can take.

For the same reason the input-funcs local is `_data` now: an input type with a `data` field shadowed
  it.

`object` is not assignable to a typed field, so `Cls(**data)` would no longer check; input funcs
  call `Cls.model_validate(_data)` instead, which takes the mapping whole, resolves the same aliases
  and leaves `exclude_unset` reporting exactly the keys that were set -- the @oneOf branch already
  worked this way.

`dict_str_any_annotation` stays as an alias, since turms is published and third-party plugins import
  it.

Co-Authored-By: Claude Opus 5 (1M context) <noreply@anthropic.com>

Claude-Session: https://claude.ai/code/session_01QEr4a9XNWRms96tmxUPXmz


## v2.1.1 (2026-09-21)

### Bug Fixes

- **ci**: Publish only when semantic-release actually cut a release
  ([`5454b2f`](https://github.com/jhnnsrs/turms/commit/5454b2f61492ee874b4e8051619116d0b6e5a6e8))

`uv publish` ran unconditionally. `semantic-release version` builds only when it cuts a release, so
  any push carrying nothing releasable -- a `build:`, `chore:` or `docs:` change -- left `dist/`
  empty and failed the job on the publish step. Both publish steps are now guarded on
  `hashFiles('dist/**')`, which is the same shape as the guard the tag-only repos get from the
  semantic-release action's `released` output.

Co-Authored-By: Claude Opus 5 (1M context) <noreply@anthropic.com>

Claude-Session: https://claude.ai/code/session_01QEr4a9XNWRms96tmxUPXmz


## v2.1.0 (2026-09-21)

### Documentation

- **examples**: Repair the rath-usage example
  ([`65513cc`](https://github.com/jhnnsrs/turms/commit/65513cc445d15694e24936ba8bf9da11dde81bcd))

`your_library/proxies.py` imported `current_rath` from `rath.rath` and used it as the fallback in
  all four proxies. That contextvar is gone, so the module raised on import and took `main.py` with
  it.

There is no implicit client to fall back to any more, so the proxies take their rath outright and
  `main.py` passes the one it opened. The generated `your_library/schema.py` is hand-edited to match
  rather than regenerated -- its schema is `countries.trevorblades.com`, so regenerating needs the
  network -- and the same two-line change appears in `README.md` here and in the root `README.md`,
  which repeated "defaults to the currently active client" as if it still meant something.

Also fixes a 9-space list item in the README's config block, which made the YAML it tells you to
  copy invalid.

Co-Authored-By: Claude Opus 5 (1M context) <noreply@anthropic.com>

### Features

- Client-class generation
  ([`59d8a4a`](https://github.com/jhnnsrs/turms/commit/59d8a4ae510a943ce3e3430f79a90a1432a09cb6))

Baseline commit of the in-flight `client-class` work: `FuncsPlugin` can generate one client class
  per SDK, with `client_class`, `client_bases`, `bound_kwargs`, `reserved_names` and
  `reserved_from`.

Tests: 268 pass, 2 skipped.

Co-Authored-By: Claude Opus 5 (1M context) <noreply@anthropic.com>

- External_modules, so one project can generate over another's types
  ([`1235f47`](https://github.com/jhnnsrs/turms/commit/1235f477a3f39b76dc5d765ebf20f8428fcda716))

Lets a package ship its wire vocabulary in one module and its fragments, operations and client in a
  second that *imports* the first, instead of regenerating every enum and input into both.

external_modules: - module: rekuest.protocol.schema kinds: [enum, input] from_project:
  rekuest_protocol # optional

Class names are **derived**, not listed: `style_enum_class` and `style_inputtype_class` are pure
  functions of the GraphQL typename and the styler list, so a project declaring the same `stylers:`
  computes exactly the names the other one exported. Nothing reads the other project's output, so
  there is no ordering dependency and no artifact to go stale. `from_project` checks the two styler
  lists agree, which is the only way they can disagree; `names:` is the override when they must.

`ClassRegistry.seed_external` runs before the plugin loop, which is correctness rather than
  tidiness. Left to reference time, a missing input or enum fails quietly: `recurse_type_annotation`
  raises an opaque "did you register this scalar?", a fragment's enum field becomes a string
  annotation whose `model_rebuild()` then fails at import, and `funcs` forward-references its
  literal placeholder into a module-level `SHOULD_NOT_BE_USED.model_rebuild()`.

Imports are registered where a type is *referenced*, not where it is seeded, so an unreferenced
  external type costs nothing.

Two fixes it needed on the way:

- `reference_enum` returned the freshly styled name where `reference_inputtype` returns the map's.
  Identical until a `names:` override exists, wrong the moment one does. -
  `generate_enum`/`generate_inputtype` opened with a bare `assert`, which `run.py` wrapped into an
  unhelpful "EnumsPlugin failed!". They raise a `RegistryError` naming the type now, and the plugins
  skip external types outright rather than colliding.

turms: 277 pass, 2 skipped (268 + 9).

Co-Authored-By: Claude Opus 5 (1M context) <noreply@anthropic.com>


## v2.0.2 (2026-09-01)

### Bug Fixes

- Input funcs respects is union_targert
  ([`c9b05cd`](https://github.com/jhnnsrs/turms/commit/c9b05cd670cd2ab4a8bbf6361510dd073d4845a1))


## v2.0.1 (2026-08-24)

### Bug Fixes

- **strawberry**: Give omittable input fields a Python default
  ([`f389cf9`](https://github.com/jhnnsrs/turms/commit/f389cf9416eeb66f47d5066b2a287d15bc948751))

StrawberryPlugin.generate_inputs() only ever passed description/ deprecation_reason to
  strawberry.field(...), never reading a field's GraphQL default_value. An input field a caller is
  allowed to omit - because it's nullable, or because the schema gives it a default - was still
  generated as a required keyword-only argument on the dataclass. Any client omitting the field
  crashed construction with a "missing required keyword-only argument" TypeError instead of falling
  back to null/the schema default.

InputsPlugin (used for client-side codegen) already computes this correctly via
  has_default/omittable; this mirrors that logic for the server-side StrawberryPlugin, reusing the
  existing default/default_factory convention from default_generate_directives for mutable
  (list/dict) defaults.


## v2.0.0 (2026-08-24)

### Bug Fixes

- Description
  ([`2b8a5d3`](https://github.com/jhnnsrs/turms/commit/2b8a5d394a3c5049f7e7380237f58595da0eca86))

- Newer python support
  ([`697c8a5`](https://github.com/jhnnsrs/turms/commit/697c8a5214b9f33d1a06ceb7c7133779b60f4879))

- Removal of faulty examples
  ([`6349936`](https://github.com/jhnnsrs/turms/commit/6349936179a8d7144f0a1623c81a95da06629635))

### Features

- Input types have now validation aliases and serialization aliases
  ([`ed1c155`](https://github.com/jhnnsrs/turms/commit/ed1c155adb122d9d5b9fbcabc2a9e7047c7330d5))

- More spec compliance (skip include etc)
  ([`b69090e`](https://github.com/jhnnsrs/turms/commit/b69090e658171a113c0bbbd35d390c5489bf3aaf))

- New annotation modes
  ([`bbd2ca7`](https://github.com/jhnnsrs/turms/commit/bbd2ca74c7de39232f2578aee31fb3f1b9c27c23))

- Rewritten for pydantic v2
  ([`fbd6eca`](https://github.com/jhnnsrs/turms/commit/fbd6ecaf494bd5f62996b6431e70a5d97b1d18d9))

### Refactoring

- Drop the pydantic v1 option spellings
  ([`a8b5b17`](https://github.com/jhnnsrs/turms/commit/a8b5b17e4ca241d78d5b241437c430c995ac1a14))

`OptionsConfig` could still emit `allow_mutation` and `orm_mode` into the generated `model_config`.
  Both are pydantic v1 keys that v2 rejects, so every consuming project importing such a module got
  a `UserWarning` ("'allow_mutation' has been removed" / "'orm_mode' has been renamed to
  'from_attributes'") and the option silently did nothing.

- `orm_mode` is replaced by `from_attributes`, which is what actually reaches the generated
  `ConfigDict`. - `allow_mutation` has no v2 equivalent here; immutable models are the `freeze`
  section's job, so the key is gone rather than silently translated.

Both spellings are intercepted by a before-validator that names the replacement — `OptionsConfig`
  forbids extras, so otherwise they would have failed as an anonymous "extra inputs are not
  permitted".

`unit_test_with` gains `strict_warnings`, which runs the generated module under `-W
  error::UserWarning`. The generated code executes in a subprocess, so a filter set by the test
  process never reached it; without this the new regression test passes even with a v1 key
  re-introduced.

Co-Authored-By: Claude Opus 5 (1M context) <noreply@anthropic.com>

- Normalize the deprecated pydantic_version key away
  ([`336cf7f`](https://github.com/jhnnsrs/turms/commit/336cf7f5c9389ff90e783da2b2c1524866c5a7ee))

Storing the accepted "v2" value meant a dumped configuration carried the dead key forward into
  generated project.json files. The validator now returns None once the v1 check has passed.

Co-Authored-By: Claude Opus 5 (1M context) <noreply@anthropic.com>

- Remove the pydantic v1 generation target
  ([`388e3ee`](https://github.com/jhnnsrs/turms/commit/388e3eec60e3e4ee09ffadec2497699f5cbefbe2))

Turms now only emits pydantic v2 code. The forked generation paths are gone and the v2 arm is
  unconditional:

- `generate_config_class_pydantic` (the v1 `class Config:` emitter) and the
  `generate_pydantic_config` dispatcher are deleted; the former `generate_config_dict` takes over
  the `generate_pydantic_config` name. - forward references always resolve via `model_rebuild()`
  (was `update_forward_refs()` on v1). - discriminated unions and direct `@oneOf` unions are no
  longer gated behind a version check, so they lose their degraded wrapper-class fallback.

`pydantic_version` stays accepted as a no-op so existing configurations that say `pydantic_version:
  v2` keep loading; `v1` now raises a validation error naming the release and the migration.

Also fixes the surviving v2 arm of `generate_arguments_config`, which gated on
  `plugin_config.arguments_allow_population_by_field_name is not None` (a bool, so always true) and
  then read the unrelated `config.options.allow_population_by_field_name`. Every generated
  `Arguments` class carried a junk `model_config = ConfigDict(populate_by_name=None)` and the plugin
  flag did nothing. It now emits `populate_by_name=True` only when the flag is set, and nothing
  otherwise.

The four `*_v1.py` test modules are removed; the tests parametrized over `["v1", "v2"]` keep their
  v2 case. `test_multiple_forward_references` asserted on the v1 `update_forward_refs` spelling and
  so matched nothing under the v2 default — it now asserts on `model_rebuild` and that the calls are
  actually present.

Co-Authored-By: Claude Opus 5 (1M context) <noreply@anthropic.com>


## v1.2.1 (2026-08-02)

### Bug Fixes

- No two kinds of literals
  ([`c9f2b8b`](https://github.com/jhnnsrs/turms/commit/c9f2b8b1713d94bc5c59d2cfe217c26bea4f58fc))


## v1.2.0 (2026-07-31)

### Features

- Oneof support + unionElementof (discriminated union)
  ([`38a39ef`](https://github.com/jhnnsrs/turms/commit/38a39ef9b4d8f498fea34216327af426193583c0))


## v1.1.0 (2026-07-27)

### Features

- Add coercible inputs (beyond scalars)
  ([`2fd2279`](https://github.com/jhnnsrs/turms/commit/2fd2279b0e25c91865af23e84cb86f6fc0f6d086))


## v1.0.1 (2026-07-06)

### Bug Fixes

- Add interface to type coercion on specific narrow type mutations
  ([`e044a8c`](https://github.com/jhnnsrs/turms/commit/e044a8cb88da3765dc257403b6327464de7431b9))


## v1.0.0 (2026-06-22)

### Bug Fixes

- Input funcs
  ([`bc3aa14`](https://github.com/jhnnsrs/turms/commit/bc3aa14541e530ad4f2cfc1483a5f929a5792b93))

### Features

- Document UNSET defaults model and input_funcs plugin
  ([`caad384`](https://github.com/jhnnsrs/turms/commit/caad38464eb833f060733b33f107a06502f48ad9))

GraphQL schema defaults are no longer baked into the generated client: defaulted fields become
  optional `= None` and the value is owned by the server. Convenience functions default optionals to
  an UNSET sentinel and build the payload conditionally, so callers must serialize with
  exclude_unset=True — a breaking change for existing executor proxies.

- add migration guide (migration-defaults-unset) covering the UNSET model, the
  GraphQLDefault/Deprecated markers, and the required proxy change - add reference page for the new
  input_funcs factory plugin - document the new global config options (coercible_scalars,
  graphql_default_class, deprecated_class, document_field_metadata, unset_type_class,
  unset_instance) and the InputFuncsPlugin row - note the exclude_unset contract in the funcs plugin
  docs

BREAKING CHANGE: executor proxies must serialize variables with exclude_unset=True; schema defaults
  are no longer baked into client models.

- Fixes the default type
  ([`2ea0361`](https://github.com/jhnnsrs/turms/commit/2ea03614d9fa128393c0334d1f85e46b071b3bbf))

### Breaking Changes

- Executor proxies must serialize variables with exclude_unset=True; schema defaults are no longer
  baked into client models.


## v0.12.0 (2026-06-12)

### Bug Fixes

- New teadme and autodetect env
  ([`15d52f7`](https://github.com/jhnnsrs/turms/commit/15d52f7aa987c46c5c44e5745acc5ef2b4e4c3db))

### Features

- Add template plus documentation section
  ([`f663e25`](https://github.com/jhnnsrs/turms/commit/f663e25e41d4b3b4903fd427b5e9d326189e50fb))


## v0.11.0 (2026-06-12)


## v0.10.3 (2026-06-12)

### Features

- Add ruff
  ([`d587bd0`](https://github.com/jhnnsrs/turms/commit/d587bd09b18a1debe996cf43c5c12adff84da870))


## v0.10.2 (2026-04-13)

### Bug Fixes

- Add copilot insturctions
  ([`db4c9b0`](https://github.com/jhnnsrs/turms/commit/db4c9b0ac2d6002d7de9c662ac6361a3430c21c9))

- Add strawberry one of support
  ([`b8d5cd8`](https://github.com/jhnnsrs/turms/commit/b8d5cd8fc5668569bbd8a0fe13adb9f1c98d0d94))

- Fi support for spread in union
  ([`84b70a8`](https://github.com/jhnnsrs/turms/commit/84b70a8a9c22cffb976c2143d27d518ac293d462))

- Trying to
  ([`a25d6a9`](https://github.com/jhnnsrs/turms/commit/a25d6a96d0bf63b5ecd5ee67fcf776005387a9f5))


## v0.10.1 (2025-10-29)

### Bug Fixes

- Ensure deterministic output by sorting
  ([`1035bbb`](https://github.com/jhnnsrs/turms/commit/1035bbb785ea45f9978b2464b9b627872efd7743))


## v0.10.0 (2025-08-22)

### Features

- Add abbility to omit graphql validation rules if unessaary
  ([`78dffa7`](https://github.com/jhnnsrs/turms/commit/78dffa780975da4b5c145a8bb2407f5d4d2ee4dd))


## v0.9.2 (2025-07-30)

### Bug Fixes

- Add suport for deterministic output order
  ([`957d152`](https://github.com/jhnnsrs/turms/commit/957d1521bee013c08d1ab6d6863f5eda10bd53bc))

Sort document files to produce deterministict output order.

- Add support for topological ordering
  ([`768ffa3`](https://github.com/jhnnsrs/turms/commit/768ffa39518c2e7056c8319686bd47db4a514ea4))


## v0.9.1 (2025-07-30)

### Bug Fixes

- Add more tests
  ([`fc20d3e`](https://github.com/jhnnsrs/turms/commit/fc20d3eac7fe23433692c0d7c4a63eebab5280f0))


## v0.9.0 (2025-05-15)

### Features

- Added in "coercible types" that allow for the funcs plugin to provide a union typealis for all
  values that are coercible through the pydantic serialization.
  ([`7fb38d4`](https://github.com/jhnnsrs/turms/commit/7fb38d4770af69442f33aa8eb5b775f2ffc9f91d))


## v0.8.7 (2025-05-12)

### Bug Fixes

- Add requests dependency to project and update version in lock file
  ([`7df85d4`](https://github.com/jhnnsrs/turms/commit/7df85d4d40b1f435e6f2040576203b0307cd5261))


## v0.8.6 (2025-05-12)

### Bug Fixes

- Add Python 3.10 to CI workflow matrix and clean up test command
  ([`b828fc3`](https://github.com/jhnnsrs/turms/commit/b828fc39f983e7dc7fae241cb5efa15ff0fcc051))

- Update installation instructions in README
  ([`f7e30ca`](https://github.com/jhnnsrs/turms/commit/f7e30ca7c2b7d9800b8144b740cb07e1db150c37))

- Update semantic release
  ([`442e2d3`](https://github.com/jhnnsrs/turms/commit/442e2d38912e2cef195d390e022ed655ccb3991a))


## v0.8.5 (2025-05-12)

### Bug Fixes

- Add semantic release and pin python version
  ([`1282d81`](https://github.com/jhnnsrs/turms/commit/1282d81a52e1975463f70a1650ea5fca16ba3c4c))

- Changed readme
  ([`ab89ba1`](https://github.com/jhnnsrs/turms/commit/ab89ba17e0fe31600a9c7d19c08810e6c95cd60f))

### Features

- Typing + semantic release
  ([`3faafe3`](https://github.com/jhnnsrs/turms/commit/3faafe31d2d8337f411d9976e673c1f5b04a3b60))


## v0.8.4 (2024-12-15)


## v0.8.3 (2024-11-15)


## v0.7.0 (2024-11-12)


## v0.6.0 (2024-09-20)


## v0.5.0 (2024-01-23)


## v0.4.3 (2023-07-18)


## v0.4.2 (2023-05-01)


## v0.4.0 (2023-03-18)


## v0.3.1 (2023-02-24)


## v0.3.0 (2023-01-13)

### Bug Fixes

- Double fragments, fix: mypy typing
  ([`96c0f8f`](https://github.com/jhnnsrs/turms/commit/96c0f8f2f219a7fb36c3022af3da082713289a71))

- Failing test
  ([`9b44d7a`](https://github.com/jhnnsrs/turms/commit/9b44d7a95171cd13a38b9e7baed9a8047845f59b))

- Funcs: if args are list
  ([`924ab30`](https://github.com/jhnnsrs/turms/commit/924ab303e889b7a403db7334a1b2b128264130d8))

- Missing field, added optional dep isort
  ([`787e594`](https://github.com/jhnnsrs/turms/commit/787e594e4df591b682abc69be184a778823aa094))

- Remove tests
  ([`dcd599a`](https://github.com/jhnnsrs/turms/commit/dcd599a72b87d9d764f4d3b4dfdc56b60aef8312))

- Typo
  ([`0425017`](https://github.com/jhnnsrs/turms/commit/0425017f66a8e22d922fba30c3a48c9bf2d359ed))

### Features

- Documentation support for operations
  ([`00adc6b`](https://github.com/jhnnsrs/turms/commit/00adc6b13fb68d2b479bd5135f1235efc9172f44))
