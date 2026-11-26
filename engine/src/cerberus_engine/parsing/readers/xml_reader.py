"""Read XML elements without accepting DTDs or external entities."""

from collections import Counter
from collections.abc import Mapping

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from cerberus_engine.parsing.errors import fail
from cerberus_engine.parsing.models import ParsedField, ReadRecord


class XmlReader:
    reader_version = "xml-v1"

    def read_source(self, source, options):
        source.check_cancel()
        data = source.read_document()
        try:
            root = ElementTree.fromstring(data, forbid_dtd=True, forbid_entities=True, forbid_external=True)
        except DefusedXmlException:
            raise fail("PARSE_UNSAFE_XML", "DTD and entity declarations are not supported.", "parser.readers.xml") from None
        except ElementTree.ParseError:
            raise fail("PARSE_INVALID_XML", "The XML document could not be decoded.", "parser.readers.xml") from None
        path = options.get("path", ".")
        namespaces = options.get("namespaces", {})
        iterate = options.get("iterate", False)
        include_attributes = options.get("include_attributes", True)
        include_text = options.get("include_text", True)
        ancestor_attributes = options.get("ancestor_attributes", False)
        max_depth = options.get("max_depth", 128)
        max_fields = options.get("max_fields", 100000)
        if (not isinstance(path, str) or not isinstance(namespaces, Mapping) or
                any(not isinstance(key, str) or not isinstance(value, str) for key, value in namespaces.items()) or
                type(iterate) is not bool or
                type(include_attributes) is not bool or type(include_text) is not bool or
                type(ancestor_attributes) is not bool or
                not (include_attributes or include_text) or
                type(max_depth) is not int or not 1 <= max_depth <= 256 or
                type(max_fields) is not int or max_fields < 1):
            raise fail("READER_INVALID_OPTIONS", "XML reader options are invalid.", "parser.readers.xml")
        paths = {}
        parents = {}
        chains = {}

        def locate(element, current, parent, index, depth, ancestors=()):
            source.check_cancel()
            if depth > max_depth:
                raise fail("PARSE_DEPTH_LIMIT", "The XML document exceeds the depth limit.", "parser.readers.xml")
            paths[id(element)] = current
            parents[id(element)] = (parent, index)
            if ancestor_attributes:
                chains[id(element)] = ancestors + (element,)
            counts = Counter()
            for child_index, child in enumerate(element):
                counts[child.tag] += 1
                locate(child, current + "/" + child.tag + f"[{counts[child.tag]}]", current, child_index,
                       depth + 1, ancestors + (element,) if ancestor_attributes else ())

        locate(root, "/" + root.tag + "[1]", None, None, 0)

        def read_fields(element):
            source.check_cancel()
            current = paths[id(element)]
            if include_attributes:
                for name, value in element.attrib.items():
                    source.check_cancel()
                    field_path = current + "/@" + name
                    yield ParsedField(field_path, value, locator={"kind": "xml", "path": field_path})
            if include_text and element.text is not None:
                field_path = current + "/text()"
                yield ParsedField(field_path, element.text, locator={"kind": "xml", "path": field_path})
            if include_text and len(element) == 0 and element.text is None and not element.attrib:
                yield ParsedField(current, "", locator={"kind": "xml", "path": current},
                                  context={"xml_empty_element": True})
            for child in element:
                yield from read_fields(child)
                if include_text and child.tail is not None:
                    field_path = paths[id(child)] + "/tail()"
                    yield ParsedField(field_path, child.tail, locator={"kind": "xml", "path": field_path})

        sequence, found = 0, False
        try:
            selected = (root,) if path == "." else root.iterfind(path, namespaces)
            for element in selected:
                found = True
                source.check_cancel()
                records = iter(element) if iterate else (element,)
                for item in records:
                    fields = []
                    for field in read_fields(item):
                        fields.append(field)
                        if len(fields) > max_fields:
                            raise fail("PARSE_FIELD_LIMIT", "The XML record exceeds its field limit.", "parser.readers.xml")
                    parent, index = parents[id(item)]
                    locator = {"kind": "xml", "path": paths[id(item)]}
                    parent_locator = {"kind": "xml", "path": parent} if parent is not None else None
                    context = {}
                    if ancestor_attributes:
                        context = {"xml_element_type": item.tag, "xml_attribute_chain": [
                            {"path": paths[id(ancestor)], "scope": "self" if ancestor is item else "ancestor",
                             "attributes": dict(ancestor.attrib)} for ancestor in chains[id(item)]]}
                    yield ReadRecord(tuple(fields), locator, source_sequence=sequence,
                                     locator_schema_version="xml-path-v1", parent_locator=parent_locator,
                                     element_index=index, **({"context": context} if ancestor_attributes else {}))
                    sequence += 1
        except (SyntaxError, KeyError, TypeError):
            raise fail("READER_INVALID_OPTIONS", "The XML selection path is invalid.", "parser.readers.xml") from None
        if not found:
            raise fail("PARSE_PATH_NOT_FOUND", "The selected XML path was not found.", "parser.readers.xml")
