"""Common utility functions for the storage manager."""

import json
import re

from bson.objectid import ObjectId

# Barcodes in general
BARCODE_REGEXP = re.compile("^[0-9]{1,13}$")
DUMMY_BARCODE_BASE = "099000000000"

VIRTUAL_BARCODE_ISSUE_FORMAT = "0429999%6d"

def optional_leading_zero(string):
    """Make a regexp that makes the leading zero optional.
    Useful for barcode strings."""
    return string[0] + "?" + string[1:]

# For things that are part of Makespace:
INVENTORY_PREFIX = "042"
INVENTORY_SHORT_PREFIX = INVENTORY_PREFIX.removeprefix("0")
INVENTORY_BARCODE_BASE = INVENTORY_PREFIX + "000000000"
INVENTORY_BARCODE_REGEXP = re.compile("^" + optional_leading_zero(INVENTORY_PREFIX) + "[0-9]{10}$")

# For things that members have brought in:
MEMBER_ITEM_PREFIX = "048"
MEMBER_ITEMS_BARCODE_BASE = MEMBER_ITEM_PREFIX + "000000000"
# split the digits into member number (6 digits) and item number (4 digits):
MEMBER_ITEMS_BARCODE_REGEXP = re.compile("^" + optional_leading_zero(MEMBER_ITEM_PREFIX) + "([0-9]{6})([0-9]{4})$")

# TODO: member numbers DB?  Or get the authorisation system to do all of that?

def member_property_numbers(barcode):
    """Return the member number and their item number, from a barcode."""
    matched = MEMBER_ITEMS_BARCODE_REGEXP.match(str(barcode))
    return ((int(matched.group(1)), int(matched.group(2)))
            if matched
            else None)

def is_stock(barcode):
    """Return whether a barcode is a stock barcode."""
    return not (is_inventory(barcode) or is_member_property(barcode))

def is_barcode(code):
    """Return whether a string looks like a barcode (rather than name).
    If an int is given, it is assumed to be a barcode."""
    return (isinstance(code, int)
            or (isinstance(code, str)
                and BARCODE_REGEXP.match(code)))

def is_inventory(barcode):
    """Return whether a barcode is an inventory barcode."""
    return INVENTORY_BARCODE_REGEXP.match(str(barcode))

def is_member_property(barcode):
    """Return whether a barcode is a member's property barcode."""
    return MEMBER_ITEMS_BARCODE_REGEXP.match(str(barcode))

def tidy_dictionary(dictionary):
    """Return a copy of a dictionary with empty strings removed.
    MongoDB ObjectIds are also removed."""
    return ({k: v for k, v in dictionary.items()
             if v != "" and not isinstance(v, ObjectId)}
            if dictionary
            else {})

def by_name(collection):
    """Return a dictionary of a collection's contents, with the names as the keys."""
    return {entry['Name']: entry for entry in collection.find({})}

def convert_string(raw):
    """Convert a string to int or float if possible;
    or a data structure from JSON if it looks likely.

    Intended for loading data from a CSV file."""
    if isinstance(raw, str) and raw.startswith('{') and raw.endswith('}'):
        try:
            jtext = raw.replace("'", '"')
            return json.loads(jtext)
        except Exception:
            return raw
    try:
        return int(raw)
    except ValueError:
        try:
            return float(raw)
        except ValueError:
            return raw

def normalise_barcode(barcode):
    """Return a barcode as a string, based on the given input which
    may be a string or an int.

    If it is a number with fewer than 12 digits, it is suffixed with
    as many digits as needed from our inventory barcode numbering
    base.  It may also be given as a dictionary, from which the
    'Barcode' entry is used, so this is as far as possible a universal
    way of getting a barcode matching a description.

    """
    barcode_string = str(barcode['Barcode']
                         if isinstance(barcode, dict)
                         else barcode)
    return (INVENTORY_BARCODE_BASE[:13-len(barcode_string)] + (barcode_string or "0")
            if len(barcode_string) < 12 # allow for UPC-12, but our own are EAN-13
            else barcode_string)

BARCODE_FIELDS = set([
    'Barcode', 'Location'
    ])

def normalise_field(key, value):
    """If a field is expected to be a barcode, pad it out appropriately.
    Otherwise, convert it to an integer if possible."""
    return (int(normalise_barcode(value))
            if key in BARCODE_FIELDS and is_barcode(value)
            else convert_string(value))

def convert_dict_entries(row):
    """Convert strings in the data to int or float if possible;
    or JSON if it looks likely.
    Pad barcode numbers where detected."""
    return {k: normalise_field(k, v) for k, v in row.items()}

def filter_empties(dictionary):
    """Return a copy of a dictionary with empty entries removed.
    Numeric zeroes are kept, but None and empty strings are dropped.
    Also, remove a field that is part of the mechanism but not the data."""
    return {k: v for k, v in dictionary.items()
            if (v or (v == 0)) and v != "referring_page"}
