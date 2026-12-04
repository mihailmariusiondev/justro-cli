"""JSON Schema projection of the public WSDL's SOAP result types.

Required fields are the core fields observed throughout the training
captures. Date and document fields with nil occurrences remain optional.
Capture bodies and their values stay outside the repository.
"""
from jsonschema import Draft202012Validator

NS = "portalquery.just.ro"
SOAP = "{http://schemas.xmlsoap.org/soap/envelope/}"
XSD = "{http://www.w3.org/2001/XMLSchema}"
WSDL = "{http://schemas.xmlsoap.org/wsdl/}definitions"
NIL = "{http://www.w3.org/2001/XMLSchema-instance}nil"
ENUMS = {"institutii": "Institutie", "categorii": "CategorieCaz", "stadii": "StadiuProcesual", "documente": "DocumentSedinta"}
OPERATIONS = {"CautareDosare": "Dosar", "CautareDosare2": "Dosar", "CautareSedinte": "Sedinta"}


def record(required, optional="", **arrays):
    required, optional = required.split(), optional.split()
    return {
        "type": "object",
        "required": required,
        "properties": {
            **{field: {"type": "string", "pattern": r"\S"} for field in required},
            **{field: {"type": ["string", "null"], "x-optional": True} for field in optional},
            **{field: {"type": "array", "items": {"$ref": f"#/$defs/{name}"}, "x-optional": True} for field, name in arrays.items()},
        },
    }


TYPES = {
    "Dosar": record("numar data institutie dataModificare categorieCaz stadiuProcesual",
                    "numarVechi departament obiect categorieCazNume stadiuProcesualNume",
                    parti="DosarParte", sedinte="DosarSedinta", caiAtac="DosarCaleAtac"),
    "DosarParte": record("", optional="nume calitateParte"),
    "DosarSedinta": record("data", "dataPronuntare documentSedinta dataDocument complet ora solutie solutieSumar numarDocument"),
    "DosarCaleAtac": record("", "dataDeclarare parteDeclaratoare tipCaleAtac"),
    "Sedinta": record("data", optional="departament complet ora", dosare="SedintaDosar"),
    "SedintaDosar": record("numar data categorieCaz stadiuProcesual",
                           "numar_vechi ora categorieCazNume stadiuProcesualNume"),
}
VALIDATORS = {
    name: Draft202012Validator({"type": "array", "items": {"$ref": f"#/$defs/{name}"}, "$defs": TYPES})
    for name in OPERATIONS.values()
}
ENUM_VALIDATOR = Draft202012Validator({
    "type": "array", "minItems": 1, "uniqueItems": True,
    "items": {"type": "string", "minLength": 1},
})


def soap_records(root, op):
    """Read the result at its documented path, excluding explicit nil rows."""
    response = root.find(f"{SOAP}Body/{{{NS}}}{op}Response") if root.tag == SOAP + "Envelope" else None
    result = response.find(f"{{{NS}}}{op}Result") if response is not None else None
    if result is None and response is not None and not len(response) and not (response.text or "").strip():
        return []  # minOccurs=0 and observed for a real empty query
    if result is None:
        raise ValueError(f"{op}Response.{op}Result")
    tag = OPERATIONS[op]

    def records(parent, name):
        for child in parent:
            if child.tag != f"{{{NS}}}{name}":
                raise ValueError(f"{name} (unexpected element {child.tag})")
            if child.get(NIL) not in ("true", "1"):
                yield item(child, name)

    def item(element, name):
        fields = {}
        for child in element:
            field = child.tag.rsplit("}", 1)[-1]
            if child.tag != f"{{{NS}}}{field}" or field in fields:
                raise ValueError(f"{name}.{field} (unexpected namespace or duplicate)")
            spec = TYPES[name]["properties"].get(field)
            if spec is None:
                # Preserve the existing projection of extra fields.
                fields[field] = {} if len(child) else child.text
                continue
            if spec.get("type") == "array":
                subtype = spec["items"]["$ref"].rsplit("/", 1)[-1]
                if (child.text or "").strip() or any(
                    node.tag != f"{{{NS}}}{subtype}" or (node.tail or "").strip() for node in child
                ):
                    fields[field] = {}  # wrong type; do not try to parse it as rows
                else:
                    fields[field] = [] if child.get(NIL) in ("true", "1") else list(records(child, subtype))
            else:
                fields[field] = None if child.get(NIL) in ("true", "1") else {} if len(child) else child.text
        return fields

    return list(records(result, tag))


def schema_errors(records, op):
    """Yield the JSON path of each mismatch and whether the field is optional."""
    for error in VALIDATORS[OPERATIONS[op]].iter_errors(records):
        path = tuple(error.absolute_path)
        if error.validator == "required":
            missing = next(key for key in error.validator_value if key not in error.instance)
            path = (*path, missing)
        yield path, error.schema.get("x-optional", False) if error.validator != "required" else False


def missing_optional(records, name, prefix=()):
    for index, row in enumerate(records):
        for field, spec in TYPES[name]["properties"].items():
            if not spec.get("x-optional"):
                continue
            path = (*prefix, index, field)
            value = row.get(field)
            if value is None or value == [] or isinstance(value, str) and not value.strip():
                yield path
            elif isinstance(value, list):
                subtype = spec["items"]["$ref"].rsplit("/", 1)[-1]
                yield from missing_optional(value, subtype, path)
