---
sidebar_position: 8
sidebar_label: "Client"
---

# Client

This plugin generates one class whose methods are the operations of your documents:

```python
class BeastApi:
    def get_beasts(self) -> list[Beast]:
        return self.execute(GetBeasts, variables).beasts
```

Each method hands its operation to `execute`, `aexecute`, `subscribe` or `asubscribe` of `self`.
The class it is mixed into, or one of `client_bases`, provides them.

## Several clients

With `group_by` the operations become one mixin per group, and `clients` are made of these:

```yaml
- type: turms.plugins.client.ClientPlugin
  client_class: BeastApi
  group_by: {type: root_field_directive, directive: auth, argument: required_scopes}
  clients:
    BeastReader: [beast_read]
```

```python
class BeastReadOperations: ...


class BeastWriteOperations: ...


class BeastApi(BeastReadOperations, BeastWriteOperations): ...


class BeastReader(BeastReadOperations): ...
```

An operation with several values is in a client that lists them all, one with none in every
client. A value no operation has is an error.
