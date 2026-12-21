"""Attribute handling for the storage manager."""

import logging
from fastapi import APIRouter

from . import assets_database
from . import utils

attributes_router = APIRouter()

log = logging.getLogger(__name__)
log.setLevel(logging.DEBUG)

def type_attribute(typename, attr, all_types=None, default=None):
    """Return an attribute of a type."""
    if all_types is None:
        all_types = assets_database.types_by_name()
    while True:
        if typename not in all_types:
            return (default, False)
        if (value := all_types[typename].get(attr)):
            return (value, typename)
        if not (typename := all_types[typename].get('Parent')):
            return (default, False)

def item_attribute(item, attr, local_only=None):
    """Return an attribute of an item.

    This may be defined by the item itself, or in its type hierarchy.

    The item may be specified by name or by barcode.

    The result is a tuple of the value and the type that defined it."""
    item_dict = assets_database.lookup(item)
    if item_dict is None:
        return (None, False)
    if attr in item_dict and item_dict[attr]:
        return (item_dict[attr], True)
    if local_only:
        return (None, False)
    all_types = assets_database.types_by_name()
    key = 'Name' if item_dict['kind'] == 'type' else 'Type'
    try:
        if item_dict[key] in all_types:
            return type_attribute(item_dict[key], attr, all_types=all_types)
    except KeyError:
        log.debug("Key %s not present in %s", key, item_dict)
    return (None, False)

@attributes_router.get("/attribute/{item}/{attr}")
async def attribute(item, attr):
    """FastAPI wrapper for `item_attribute`.

    The result is returned as a dictionary binding the attribute's name to
    a tuple of its value and the type that defined the value."""
    return {attr: item_attribute(item, attr)}

@attributes_router.get("/attributes/{item}/{attrs}")
async def attributes(item, attrs):
    """Return selected attributes of this item.

    The selection is given as a semicolon-separated string.

    The result is a dictionary binding attribute names to tuples of
    the value and its provenance.
    """
    item_dict = assets_database.lookup(item)
    return {attr: value
            for attr in attrs.split(';')
            if (value := item_attribute(item_dict, attr))}

@attributes_router.get("/attributes_defined_by_type/{typename}")
def attributes_defined_by_type(typename):
    """Return the attributes defined by a type.
    The result format is the same as that of /attributes."""
    found = assets_database.types_data().find_one({'Name': typename})
    return {k: [v, typename]    # return in the [[value, provenance] ...] format
            for k, v in utils.tidy_dictionary(found).items()} if found else None

@attributes_router.get("/all_attributes/{item}")
async def all_attributes(item):
    """Return all the attribute keys, provenances and values for an item.
    The result is s dictionary keyed by attribute name, binding to tuples
    of the value and the type where the value was defined.  Values defined
    directly in the item have True for their defining type."""
    all_types = assets_database.types_by_name()
    attrs_dict = {k: (v, True)
                  for k, v in utils.tidy_dictionary(assets_database.lookup(item)).items()}
    print("all_attributes initial dictionary")
    for k, v in attrs_dict.items():
        print("  ", k, v)
    print("---")
    type_name = attrs_dict['Type' if 'Type' in attrs_dict else 'Name'][0]
    print("all_attributes type name", type_name)
    while (type_dict := all_types.get(type_name)):
        print("got type dict")
        for k, v in utils.tidy_dictionary(type_dict).items():
            if k not in attrs_dict:
                print("  adding", k)
                attrs_dict[k] = (v, type_name)
            else:
                print("  already got", k)
        type_name = type_dict.get('Parent')
        print("moving up to type", type_name)
    print("all_attributes returning:")
    for k, v in attrs_dict.items():
        print("  ", k, v)
    print("---")
    return attrs_dict
