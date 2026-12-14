#!/usr/bin/env python3

"""API server for managing where we store physical things at makespace.org."""

import csv
import io
import json
import logging
import re
import random
import urllib

from typing import Annotated, Any

import decouple
import pymongo

from bson.objectid import ObjectId
from fastapi import Depends, FastAPI, HTTPException, Request, Form, Body
from fastapi.responses import StreamingResponse
from fastapi.middleware.cors import CORSMiddleware

from . import auth

log = logging.getLogger(__name__)
log.setLevel(logging.DEBUG)

# Anyone may read; every other method needs a Keycloak login (see auth.py).
storage_manager = FastAPI(dependencies=[Depends(auth.enforce_write_policy)])

storage_manager.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Barcodes in general
BARCODE_REGEXP = re.compile("^[0-9]{1,13}$")
DUMMY_BARCODE_BASE = "099000000000"

# For things that are part of Makespace:
INVENTORY_BARCODE_BASE = "042000000000"
INVENTORY_BARCODE_REGEXP = re.compile("^0?42[0-9]{10}$")

# For things that members have brought in:
MEMBER_ITEMS_BARCODE_BASE = "048000000000"
# split the digits into member number (6 digits) and item number (4 digits):
MEMBER_ITEMS_BARCODE_REGEXP = re.compile("^0?44([0-9]{6})([0-9]{4})$")

# TODO: member numbers DB?  Or get the authorisation system to do all of that?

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

def member_property_numbers(barcode):
    """Return the member number and their item number, from a barcode."""
    matched = MEMBER_ITEMS_BARCODE_REGEXP.match(str(barcode))
    return ((int(matched.group(1)), int(matched.group(2)))
            if matched
            else None)

def is_stock(barcode):
    """Return whether a barcode is a stock barcode."""
    return not (is_inventory(barcode) or is_member_property(barcode))

# Some suggested field names for inventory items.  Each entry is the
# name followed by an explanatory text suitable for use as a tooltip.
# The explanatory text begins with a "*" if the field is meaningful to
# the storage manager software; fields without this are simply stored
# by it, along with arbitrary other fields not listed here: these are
# simply suggestions offered in the editing form.  A third entry in the
# list indicates what type of editing widget to provide for it.
INVENTORY_FIELDS = [
    ['Barcode', "*The barcode of the item."],
    ['Name', "*The name of the item"],
    ['Location', "*The immediately surrounding location of the item.", 'location'],
    ["Type", "*The type of the item", 'type'],
    ["Supplies", "*Semicolon-separated list of stock type names of supplies.", 'supplies'],
    ["Picture", "*The URL of an image to display inline."],
    ["Description", "A short free-text description of the item."],
    ["Equipment_class", "*The training class of the equipment: green=none, orange=optional, red=required", 'equipment_class'],
    ["Manufacturer", "The name of the manufacturer"],
    ["Manufacturer_URL", "This should be the home page of the manufacturer."],
    ["Manufacturer_page", "The title for the manufacturer's page for this equipment"],
    ["Manufacturer_page_URL", "This should be the manufacturer's page for this equipment."],
    ["Supplier", "The name of the company we bought this item from."],
    ["Supplier_URL", "The supplier's home page."],
    ["Supplier_page", "The title for the page for this equipment at the company we bought it from."],
    ["Supplier_page_URL", "The supplier's page for this type of equipment."],
    ["Date_acquired", "The date we acquired this equipment, as an ISOdate.", 'date'],
    ["Date_disposed",
     "The date we got rid of this equipment, as an ISOdate.  We may exclude from listing items disposed of in the past.",
     'date'],
    ["PAT_tested", "The date this equipment was last PAT tested."],
    ["Training_page", "The URL of a page in our training web site."],
    ["Owners_email", "The email of the owners (without 'mailto:')"],
    ["Grid_location", "The metre square coordinates as letters (across) and numbers (away)."],
]

TYPES_FIELDS = [
    ['Name', "*The name of the type."],
    ['Parent', "*The name of the parent type.", 'type'],
    ["Equipment_class", "*The training class of the equipment: green=none, orange=optional, red=required", 'equipment_class'],
    ['admin:Admins', "*A list of membership numbers to treat as admin for this type and its subtypes."],
    ['admin:Users', "A list of identifiers of people approved to use a type of equipment."],
    ['admin:Owners', "A list of identifiers of owners of a type of equipment."],
    ['admin:Trainers', "A list of identifiers of trainers for a type of equipment."],
]

MEMBER_PROPERTY_FIELDS = [
    ['Barcode', "*The barcode of the item."],
    ["Arrival_date", "The date you brought the item into the space.", 'date'],
    ['Location', "*The location of the item.", 'location'],
    ['Name', "A name for the item.  Does not have to be unique."],
    ['Description', "A short free-text description of the item."]
    ]

STOCK_FIELDS = [
    ['Barcode', "*The barcode of the item."],
    ["Locations", "*The locations in which this type of stock is stored."],
    "Supplier",
    "Supplier_URL",
]

STOCKTYPE_FIELDS = [
    ["Minimum_stock", "*The stock level that triggers a re-order (not implemented yet)."],
    ["Order_size", "*The order size to put in (once we have implemented assisted ordering)."],
    ["Selling_on_price", "*Defined for items we sell on to members, such as food, and laser stock."],
    "Supplier",
    "Supplier_URL",
    "allergens",
    "added-sugars_100g",
    "carbohydrates_100g",
    "energy-kcal_100g",
    "energy-kj_100g",
    "fat_100g",
    "fiber_100g",
    "proteins_100g",
    "salt_100g",
    "saturated-fat_100g",
    "sodium_100g",
    "sugars_100g",
]

_database_client = None
_types = None
_stock_types = None
_inventory = None
_stock = None
_members_property = None

def _ensure_database():
    """Ensure that we have a connection to the database."""
    global _database_client
    db_name = decouple.config('DATABASE_NAME', 'makespace-storage')
    if not _database_client:
        _database_client = pymongo.MongoClient(
            decouple.config('MONGOURI', "mongodb://localhost:27017/"),
            username=urllib.parse.quote_plus(decouple.config('MONGOUSER', "makespace")),
            password=urllib.parse.quote_plus(decouple.config('MONGOPASSWORD', "")),
            authSource=db_name,
            authMechanism='SCRAM-SHA-1')
        if _database_client is None:
            raise ConnectionError("Could not connect to database")
    return _database_client[db_name]

def types_data():
    """Get the types collection from the database.

    Each row must define a 'Name', and may define:
    - Parent (a parent type, except at the top level)
    - Preposition (if this is a type of storage location)
    """
    global _types
    if _types is None:
        _types = _ensure_database()['types']
        _types.create_index('Name', unique=True) # ignored if it already exists
    return _types

def stock_types_data():
    """Get the stock types collection from the database.

    Each row must define a 'Barcode' and a 'Name'.
    It may also define a 'description'."""
    global _stock_types
    if _stock_types is None:
        _stock_types = _ensure_database()['stock_types']
    return _stock_types

def inventory_data():
    """Get the inventory collection from the database.

    Each row must define:
    - barcode (the primary identifier in this system)
    - name
    - type
    - location (as a barcode, except for top-level locations)

    Items may also define:
    - width (in metres; this describes the side facing you by default)
    - length (in metres; this describes the side going to/from you by default)
    - height (in metres)
    - level (as a level count above the floor, e.g. in a set of shelves)
    - square (the floor square they are on, such as H3)
    """
    global _inventory
    if _inventory is None:
        _inventory = _ensure_database()['inventory']
        _inventory.create_index('Name', unique=True) # ignored if it already exists
        _inventory.create_index('Barcode', unique=True) # ignored if it already exists
    return _inventory

def stock_data():
    """Get the stock collection from the database.

    Each row must define:
    - type (which should match a type in the stock_types_data collection)
    - location (as a barcode)
    - quantity

    There may be multiple rows for the same type, as the objects may be stored
    in multiple locations.
    """
    global _stock
    if _stock is None:
        _stock = _ensure_database()['stock']
    return _stock

def members_property_data():
    """Get the members' property collection from the database.

    Each row must define:
    - Barcode
    - Location
    - Date of arrival

    It is helpful if it also defines:
    - Name
    - Description

    Any other fields may be given too.
    """
    global _members_property
    if _members_property is None:
        _members_property = _ensure_database()['members_property']
        # _members_property.create_index('Name', unique=True) # ignored if it already exists
        _members_property.create_index('Barcode', unique=True) # ignored if it already exists
    return _members_property

def name_to_id(name):
    """Return the barcode of the item with the given name."""
    item = inventory_data().find_one({'Name': name})
    if item is None:
        raise HTTPException(status_code=404, detail=f"Item {name} not found")
    return int(item['Barcode'])

def id_to_name(barcode):
    """Return the name of an item with the given barcode."""
    return inventory_data().find_one({'Barcode': barcode})['Name']

VIRTUAL_BARCODE_ISSUE_FORMAT = "042%5d00000"

def next_dummy_barcode():
    """Return the next dummy barcode."""
    return int(inventory_data().find({}).sort({'Barcode' : -1}).next()['Barcode']) + 1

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

def lookup(name_or_barcode):
    """Find an item by name or by barcode.

    The argument may be a name, or a barcode given as a string or a
    number.

    The inventory is searched first, then the stock, then the type system.

    Returns a dictionary representing the entire database entry for
    the item, with the key 'kind' set to indicate what kind of item
    was found: 'inventory', 'stock', or 'type'; or if a dictionary was
    passed in as the argument and did not indicate its kind, it is
    marked as being of an 'unknown' kind.
    """

    def mark_kind(item, kind):
        if 'kind' not in item:
            item['kind'] = kind
        return item

    if isinstance(name_or_barcode, dict):
        return mark_kind(name_or_barcode, 'unknown')

    if is_barcode(name_or_barcode):
        barcode = normalise_barcode(name_or_barcode)
        is_inv = is_inventory(barcode)
        is_memprop = is_member_property(barcode)
        print("looking up barcode", barcode)
        found = ((inventory_data
                  if is_inv
                  else (members_property_data
                        if is_memprop
                        else stock_data))()
                 .find_one({'Barcode': int(barcode)}))
        if found:
            print("found",
                  ("inventory" if is_inv
                   else ("memprop" if is_memprop else "stock")),
                   'Barcode', barcode,
                   "pointing to", found)
            return mark_kind(found, ('inventory'
                                     if is_inv
                                     else ('member-property'
                                           if is_memprop
                                           else 'stock')))
        if (found := stock_types_data().find_one({'Barcode': name_or_barcode})):
            return mark_kind(found, 'stocktype')
        print("did not find barcode", barcode, "inventory:", is_inv, "memprop:", is_memprop)
        result = {'kind': 'new_inventory' if is_inv else ('new_member_property' if is_memprop else 'new_stock'),
                'barcode': int(barcode)}
        print ("lookup result is", result)
        return result

    if (item := inventory_data().find_one({'Name': name_or_barcode})):
        return mark_kind(item, 'inventory')

    # look in stock_types before we look in stock (which is just the levels)
    if (item := stock_types_data().find_one({'Name': name_or_barcode})):
        return mark_kind(item, 'stocktype')

    if (item := stock_data().find_one({'Name': name_or_barcode})):
        return mark_kind(item, 'stock')

    if (item := types_data().find_one({'Name': name_or_barcode})):
        return mark_kind(item, 'type')

    # We don't want things in the description field to shadow more
    # specific matches; also, regex searches are slower, as they can't
    # use an index.

    if (item := inventory_data().find_one({'Description': {'$regex': name_or_barcode}})):
        return mark_kind(item, 'inventory')

    if (item := types_data().find_one({'Description': {'$regex': name_or_barcode}})):
        return mark_kind(item, 'type')

    if (item := stock_types_data().find_one({'Description': {'$regex': name_or_barcode}})):
        return mark_kind(item, 'stocktype')

    return None

def direct_contents(location_barcode, collection):
    """Return a list of things that have the given barcode as their location."""
    return list(tidy_dictionary(d)
                for d in collection.find({'Location': location_barcode}))

def inventory_contents(location, collection, recursive=False):
    """Return the contents of the given location.
    The location may be given by barcode or name.
    With the recursive flag, add a 'contents' entry for each item."""

    def add_contents(entry, collection):
        """Add to this entry a 'contents' list of the things that list it as their location.
        Recurse down."""
        things = direct_contents(entry['Barcode'], collection)
        if things:
            for thing in things:
                add_contents(thing, collection)
            entry['contents'] = things

    contents = direct_contents(lookup(location)['Barcode'], collection)
    if recursive:
        for entry in contents:
            add_contents(entry, collection)
    return contents

def set_location(location_id, barcode):
    """Set the location of an item."""
    inventory_data().update({'Barcode': barcode},
                            # force this one to its numeric form
                            {'Location': int(lookup(location_id)['Barcode'])},
                            upsert=True)

@storage_manager.get("/locations_for/{typename}")
def locations_for(typename):
    """Return the names of locations that a given type of item may be stored in.
    Uses the 'Fits' column of the types database, which is a semicolon-separated list of location types."""
    fits_string = type_attribute(typename or 'unspecified', 'Fits', default="box;shelf;cupboard;room")[0]
    print("in locations_for type", typename, "which got fits_string", fits_string)
    fitting_location_types = [loctype.strip()
                              for loctype in (fits_string.split(';')) or []]
    print("found fitting location types", fitting_location_types, "for typename", typename)
    return {'location_types': fitting_location_types,
            'locations': [item['Name']
                          for item in inventory_data().find({})
                          if item.get('Type') in fitting_location_types]}

def by_name(collection):
    """Return a dictionary of a collection's contents, with the names as the keys."""
    return {entry['Name']: entry for entry in collection.find({})}

def tidy_dictionary(dictionary):
    """Return a copy of a dictionary with empty strings removed.
    MongoDB ObjectIds are also removed."""
    return {k: v for k, v in dictionary.items()
            if v != "" and not isinstance(v, ObjectId)}

def fill_out_location(location_name):
    """Fill out an immediate location with its surrounding locations.
    The result is a list of item dictionaries, starting with the most immediately enclosing."""
    if location_name in (0, "0", "", None):
        return []
    typedefs = by_name(types_data())
    result = []
    countdown = 8               # in case of looping types
    while (item := lookup(location_name)):
        print("filling out location:", location_name, "with item", item, "of kind", item['kind'])
        if item['kind'] != 'inventory':
            # we have hit an unknown location (0) (should be with kind
            # == 'new_inventory'), so that's the end of the hierarchy
            print("end of location hierarchy")
            break
        item['Preposition'] = typedefs[item['Type']].get('Preposition', "at")
        location_name = item['Location']
        result.append(tidy_dictionary(item))
        countdown -= 1
        if countdown == 0:
            break
    return result

def full_location(item):
    """Return the full hierarchical location data for an item.
    The item may be given as a barcode, name, or dictionary."""
    item = lookup(item)
    print("making full location for item", item, "of kind", item['kind'])
    match item['kind']:
        case 'inventory':
            return fill_out_location(item['Location']) if 'Location' in item else ""
        case 'stock':
            return [fill_out_location(partial_stock)
                    for partial_stock in item.get('Locations', [])]
        case _:
            return []

def location_string(full_loc, sep=", "):
    """Return a string summarising the given hierarchical location data."""
    return ((";".join([location_string(sub) for sub in full_loc])
             if isinstance(full_loc[0], list)
             else sep.join(f"{surrounder.get('Preposition', "at")} {surrounder['Name']}"
                           for surrounder in full_loc))
            if full_loc
            else "")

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
    Numeric zeroes are kept, but None and empty strings are dropped."""
    return {k: v for k, v in dictionary.items() if v or (v == 0)}

def load_table(collection, text):
    """Load data into a database collection from a CSV POST body."""
    count = 0
    failed = 0
    for row in csv.DictReader(io.StringIO(text)):
        try:
            converted = filter_empties(convert_dict_entries(row))
            print("inserting", row, converted)
            collection.insert_one(converted)
            count += 1
        except Exception as e:
            print("problem while uploading a data table:", e)
            print("failed to load row", row)
            failed += 1
            # raise HTTPException(status_code=500, detail=f'Something went wrong: {e}')
    return {"result": f"inserted or updated {count} entries and failed to load {failed} entries",
            "loaded": count,
            "failed": failed}

def bring_to_front(left_keys, all_keys):
    """Return a list of keys with specific ones brought to the front.

    Intended for making the column names list for writing a CSV file."""
    return (left_keys + [key
                         for key in all_keys
                         if key not in left_keys and key != '_id'])

def all_keys_of_all_documents(data):
    """Return all the keys of all the documents.

    Intended for making the column names list for writing a CSV file."""
    return set().union(*[frozenset(doc.keys()) for doc in data])

def dump_table(collection, left_keys):
    """Dump data from a table into CSV form."""
    data = list(collection.find({}))
    with io.StringIO() as outstream:
        writer = csv.DictWriter(
            outstream,
            fieldnames=bring_to_front(left_keys,
                                      all_keys_of_all_documents(data)))
        writer.writeheader()
        for row in data:
            writer.writerow({k: v for k, v in row.items() if k != '_id'})
        return StreamingResponse(outstream.getvalue(),
                                 # We could put this in optionally to get browsers to download the result
                                 # but this route is probably mostly for scripted use in which case we
                                 # won't want that as we'd prefer to get the data on stdout:
                                 # headers={"Content-Disposition": 'attachment; filename="export.csv"'},
                                 media_type="text/csv")

def empty_table(collection):
    """Empty out a collection, in preparation for re-loading it from CSV."""
    collection.delete_many({})
    collection.drop()
    return {'deleted': True}

# All the paths which begin with commands must come before the path "/":

@storage_manager.post("/load-types")
async def load_types(request: Request, user: auth.AdminUser):
    """Load data into the database types from a CSV POST body."""
    return load_table(types_data(),
                      (await request.body()).decode("utf-8"))

@storage_manager.get("/dump-types")
async def dump_types_data():
    """Return the database types as CSV text."""
    return dump_table(types_data(), left_keys=['Name', 'Parent'])

@storage_manager.post("/empty-types")
async def empty_types():
    """Remove all types data, ready for re-loading from CSV."""
    empty_table(types_data())

@storage_manager.post("/load-stock-types")
async def load_stock_types(request: Request, user: auth.AdminUser):
    """Load data into the stock database types from a CSV POST body."""
    return load_table(stock_types_data(),
                      (await request.body()).decode("utf-8"))

@storage_manager.get("/dump-stock-types")
async def dump_stock_types_data():
    """Return the stock database types as CSV text."""
    return dump_table(stock_types_data(), left_keys=['Barcode', 'Name'])

@storage_manager.post("/empty-stock-types")
async def empty_stock_types():
    """Remove all stock types data, ready for re-loading from CSV."""
    empty_table(stock_types_data())

@storage_manager.post("/load-inventory")
async def load_inventory(request: Request, user: auth.AdminUser):
    """Load data into the database inventory from a CSV POST body."""
    return load_table(inventory_data(), (await request.body()).decode("utf-8"))

@storage_manager.get("/dump-inventory")
async def dump_inventory():
    """Return the database inventory as CSV text."""
    return dump_table(inventory_data(), left_keys=['Barcode', 'Name', 'Type', 'Location', 'Square'])

@storage_manager.post("/load-members-property")
async def load_members_property(request: Request, user: auth.AdminUser):
    """Load data into the database members_property from a CSV POST body."""
    return load_table(members_property_data(), (await request.body()).decode("utf-8"))

@storage_manager.get("/dump-members-property")
async def dump_members_property():
    """Return the database members-property as CSV text."""
    return dump_table(members_property_data(), left_keys=['Barcode', 'Name', 'Type', 'Location', 'Square'])

@storage_manager.post("/empty-inventory")
async def empty_inventory():
    """Remove all inventory data, ready for re-loading from CSV."""
    empty_table(inventory_data())

@storage_manager.post("/load-stock")
async def load_stock(request: Request, user: auth.AdminUser):
    """Load data into the database stock from a CSV POST body."""
    return load_table(stock_data(), (await request.body()).decode("utf-8"))

@storage_manager.get("/dump-stock")
async def dump_stock():
    """Return the database stock as CSV text."""
    return dump_table(stock_data(), left_keys=['Name', 'Location', 'Quantity'])

@storage_manager.post("/empty-stock")
async def empty_stock():
    """Remove all stock data, ready for re-loading from CSV."""
    empty_table(stock_data())

@storage_manager.get("/search")
async def search(pattern):
    """Look for matches for a pattern."""
    return {'inventory': [tidy_dictionary(m) for m in inventory_data().find({'Name': {'$regex': pattern}})],
            'stock': [tidy_dictionary(m) for m in stock_data().find({'Name': {'$regex': pattern}})],
            'types': [tidy_dictionary(m) for m in types_data().find({'Name': {'$regex': pattern}})],
            'stock_types': [tidy_dictionary(m) for m in stock_types_data().find({'Name': {'$regex': pattern}})]}

@storage_manager.get("/")
async def root():
    """Return the root document of the API."""
    return {"message": "This is the makespace.org storage manager."}

@storage_manager.get("/whoami")
async def whoami(user: auth.CurrentUser):
    """Say who the caller is: their username, level ('user' or 'admin')
    and membership number, or that they are anonymous."""
    return user.as_dict() if user else {'authenticated': False, 'level': None}

@storage_manager.get("/sites")
async def sites():
    """Return a list of top-level site names."""
    return {'sites': [site['Name'] for site in inventory_data().find({'Location': int(normalise_barcode(0))})]}

@storage_manager.get("/inventory-types")
async def inventory_types():
    """Return all the inventory types."""
    return {'types': [t['Name'] for t in types_data().find({})]}

@storage_manager.get("/stock-types")
async def stock_types():
    """Return all the stock types."""
    return {'types': sorted(set([t.get('Name', "<unnamed>") for t in stock_types_data().find({})]
                                + [t.get('Name', "<unnamed>") for t in stock_data().find({})]))}

@storage_manager.get("/top-level-types")
async def top_level_types():
    """Return the top-level types.
    This is the types that have no parent type."""
    types = list(types_data().find(
        # this stopped working, I'm not sure why; I've replaced it with the filter below
        # {'Parent': ""}
        {}
    ))
    return {'types': [t['Name'] for t in types if not t.get('Parent')]}

@storage_manager.get("/suggested_fields")
async def suggested_fields():
    """Return the suggested fields for the editor to fill in, for all the kinds of data."""
    return {'inventory': INVENTORY_FIELDS,
            'types': TYPES_FIELDS,
            'member_property': MEMBER_PROPERTY_FIELDS,
            'stock': STOCK_FIELDS,
            'stocktype': STOCKTYPE_FIELDS}

KEYWORD_ARGUMENT = None

@storage_manager.post("/update/stocktype_item")
async def update_stocktype_item(request: Request):

    def update_stocktype_item_inner(Name=KEYWORD_ARGUMENT, **kwargs):
        r = stock_types_data().find_one({'Name': Name})
        print("result of stock type update:", r)
        return r

    form = await request.form()

    print("update_stocktype_item with form values:")
    for k, v in form.items():
        print(k, "is", v)
    print("---")

    return update_stocktype_item_inner(**form)

@storage_manager.post("/update/inventory_item")
async def update_inventory_item(request: Request):
    """Update or create an inventory item."""

    def update_inventory_inner(Barcode=KEYWORD_ARGUMENT, **kwargs):
        """The argument names are capitalised because we get them directly from a data row,
        and the table column names are capitalised."""
        try:
            if not is_barcode(Barcode):
                if not kwargs.get('Name'):
                    kwargs['Name'] = Barcode
                Barcode = int(VIRTUAL_BARCODE_ISSUE_FORMAT % random.randint(0, 99999))
            r = inventory_data().update_one({'Barcode': int(Barcode)},
                                            {'$set': filter_empties(convert_dict_entries(kwargs))},
                                            upsert=True)
        except pymongo.errors.DuplicateKeyError as e:
            r = {'error': 'DuplicateKeyError', 'details': e}
        return {'updated': "inventory item",
                'result': str(r)}

    form = await request.form()

    print("update_inventory_item with form values:")
    for k, v in form.items():
        print(k, "is", v)
    print("---")

    return update_inventory_inner(**form)

@storage_manager.post("/update/member_property")
async def update_member_property(request: Request):

    def update_member_property_inner(Barcode=KEYWORD_ARGUMENT, **fields):
        barcode = str(Barcode)
        matched = MEMBER_ITEMS_BARCODE_REGEXP.match(barcode)
        if matched:
            fields['Membership_number'] = int(matched.group(1))
            fields['Member_item_number'] = int(matched.group(2))
        else:
            return {'error': f"Malformed member property barcode {barcode}"}
        r = inventory_data().update_one({'Barcode': barcode},
                                        {'$set': filter_empties(convert_dict_entries(fields))},
                                        upsert=True)
        return {'updated': "member property item",
                'result': str(r)}

    return update_member_property_inner(**await request.form())

@storage_manager.post("/update/type")
async def update_type(request: Request):
    """Update a type (for inventory items)."""

    def update_type_inner(type_name=KEYWORD_ARGUMENT, **fields):
        r = types_data().update_one({'Name': type_name},
                                    {'$set': filter_empties(convert_dict_entries(fields))},
                                    upsert=True)
        return {'created': "type",
                'result': str(r),
                'type': type_name}

    return update_type_inner(**await request.form())

@storage_manager.post("/link_stock_type")
async def link_stock_type(request: Request):
    """Link a shop barcode to a stock type."""

    def link_stock_type_inner(barcode=KEYWORD_ARGUMENT,
                              type_name=KEYWORD_ARGUMENT,
                              location=KEYWORD_ARGUMENT,
                              quantity=KEYWORD_ARGUMENT,
                              **kwargs):
        r = stock_types_data().update_one({'Barcode': barcode},
                                          {'$set': {'Name': type_name} | kwargs},
                                          upsert=True)
        data = stock_data()
        if location:
            if data.find_one({'Name': type_name,
                              'Location': location}):
                data.update_one({'Name': type_name,
                                 'Location': location},
                                {'$inc': {'Quantity': quantity}})
            else:
                data.update_one({'Name': type_name,
                                 'Location': location},
                                {'$set': {'Quantity': quantity}})
        return {'linked': "inventory item",
                'result': str(r),
                'barcode': barcode,
                'type': type_name}

    return link_stock_type_inner(**await request.form())

def links_for_item(base_url: str, item: dict):
    """Return the API links for an item."""
    links = {
        label: f"{base_url}/{label}" for label in [
            "details",
            "where",
            # "type",
        ]
    }
    if not item.get('fixed', False):
        links['move'] = f"{base_url}/move/" + "{location}"
    if False:                   # don't allow this while the project is at the demo stage
        links['delete'] = f"{base_url}/delete"
    if 'Barcode' in item and direct_contents(item['Barcode'], inventory_data()):
        links['contains'] = f"{base_url}/contains"
    return links

@storage_manager.get("/item/{item}")
async def item_home(item, request: Request):
    """Return a 'home data page' for the item.
    If the item does not exist, return a result to help create it."""
    print("in /item for", item)
    item_dict = lookup(item)
    if item_dict is None:
        return {'links': {'new': f"{request.url}/unknown"},
                'kind': 'unknown'}
    if item_dict['kind'] == 'type':
        return {'name': item_dict['Name'],
                'kind': 'type'}
    print("making new or unknown response from", item_dict)
    result = ({'kind': item_dict['kind'],
               'barcode': item_dict['barcode']}
              if item_dict['kind'].startswith('new_')
              else {'name': item_dict['Name'],
                    'type': item_dict.get('Type', 'unknown'),
                    'kind': item_dict['kind'],
                    'links': links_for_item(request.url, item_dict)})
    print("result of item_home is", result)
    return result

@storage_manager.get("/supplies/{item}")
async def supplies(item):
    """Return the supplies for an item."""
    print("getting supplies for", item)
    supply_types = [s.strip() for s in lookup(item).get('Supplies', "").split(';') if s]
    print("supply types are", supply_types)
    all_stock_types = stock_types_data()
    return {supply_type: {defn.get('description') or defn.get('Barcode', "")
                          for defn in all_stock_types.find({'Name': supply_type})}
            for supply_type in supply_types}

@storage_manager.get("/where/{item}")
async def where(item):
    """Return where an item is located.

    The item may be specified by name or by id (barcode), or may be an
    item dictionary."""
    item = lookup(item)
    match item['kind']:
        case 'inventory':
            location = full_location(item)
            return {'item': tidy_dictionary(item),
                    'nest': location,
                    'location': location_string(location)}
        case 'stock':
            return {'Name': item['Name'],
                    'locations': item['Locations']}
        case _:
            return {}

def stock_contents_at_location(location):
    """Return what is stocked at this location."""
    return list(stock_data().find({'Location': lookup(location)['Barcode']}))

def locations_of_stock(stock):
    """Return the locations of a stock type."""
    return list(stock_data().find({'Name': stock}))

@storage_manager.get("/stocked/{location}")
async def stocked(location):
    """Return the stock held at a location."""
    return stock_contents_at_location(location)

@storage_manager.get("/stock/{stocktype}")
async def stock_locations(stocktype):
    """Return the locations where a stock type is held."""
    return locations_of_stock(stocktype)

@storage_manager.get("/stock_levels/{item}")
async def stock_levels(item):
    """Return the stock levels of an item."""
    result = {'name': item,
              'levels': {id_to_name(s['Location']): s['Quantity']
                         for s in stock_data().find({'Name': item})}}
    print("stock_levels returning", result)
    return result

@storage_manager.get("/stock_details/{item}")
async def stock_details(item):
    """Return the details of a stock item."""
    return tidy_dictionary(stock_types_data().find_one({'Name': item}))

@storage_manager.post("/update/stock")
async def update_stock(request: Request):
    """Update the records of a stock type stored in a location."""

    def update_stock_inner(action=KEYWORD_ARGUMENT,
                           delta=KEYWORD_ARGUMENT,
                           location=KEYWORD_ARGUMENT,
                           stock_item=KEYWORD_ARGUMENT,
                           **_kwargs):
        location = lookup(location)['Barcode']
        delta = int(delta)
        selling = action.startswith("£")
        delta = delta * (-1 if (action[0] == '-' or selling) else 1)
        data = stock_data()
        filter_query = {'Name': stock_item,
                  'Location': location}
        if data.find_one(filter_query):
            print("already got a stock row for name", stock_item, "and location", location)
            if action == '=':
                data.update_one(filter_query,
                                {'$set': {'Quantity': delta}},
                                upsert=True)
            else:
                data.update_one(filter_query,
                                {'$inc': {'Quantity': delta}},
                                upsert=True)
        else:
            print("no existing stock row for name", stock_item, "and location", location)
            r = data.insert_one(filter_query | {'Quantity': delta})
            print("result", r)
        if selling:
            # TODO: possibly transfer item to user's ownership
            # TODO: possibly debit user's account on whiteboard 2.0
            pass
        return {'update_stock_result': f"updated {stock_item} locations.{location}"}

    return update_stock_inner(**await request.form())

@storage_manager.get("/what/{pattern}")
async def what(pattern):
    """List everything with a name matching the given pattern."""
    return {'matching': pattern,
            'matches': [tidy_dictionary(x)
                        for x in inventory_data().find({'Name': {'$regex': pattern}})]}

def hierarchical_type(item):
    """Return hierarchical type for an item.
    The item may be specified by name or by barcode."""
    item_dict = lookup(item)
    if item_dict is None:
        raise HTTPException(status_code=404, detail="Item not found")
    return parent_type_list(item_dict['Type'])

def parent_type_list(ty):
    """Return the parent types of a type."""
    typedefs = by_name(types_data())
    result = [ty]
    while True:
        ty = typedefs.get(ty, {}).get('Parent', None)
        if ty:
            result.append(ty)
        else:
            break
    return result

def is_instance(item, typename):
    """Returns whether an item is an instance of a given type or its parent types."""
    return typename in [ty['Name'] for ty in parent_type_list(typename)]

def add_types(item):
    """Add the hierarchical types to a dictionary, and return the dictionary."""
    item['types'] = hierarchical_type(item)
    return item

def subtypes_set(top):
    """Return the set of all the subtypes of a top type, hierarchically."""
    all_types = by_name(types_data())
    result = set([top])
    while True:
        how_many = len(result)
        for name, type_details in all_types.items():
            if 'Parent' in type_details and type_details['Parent'] in result:
                result.add(type_details['Name'])
        if len(result) == how_many:
            break
    return result

@storage_manager.get("/subtypes/{type_name}")
async def subtypes(type_name):
    """Return the subtypes of a given type."""
    return sorted(subtypes_set(type_name))

@storage_manager.get("/parent_types/{type_name}")
async def parent_types(type_name):
    """Return the parent types of a given type."""
    return parent_type_list(type_name)

def unique_list(incoming):
    """Return a copy of a list with duplicates omitted."""
    result = []
    for item in incoming:
        if item not in result:
            result.append(item)
    return result

@storage_manager.get("/list_type/{type_name}")
async def by_type(type_name):
    """List everything of a given type."""
    return unique_list([tidy_dictionary(add_types(x))
                        for x in inventory_data().find({'Type': {'$in': list(subtypes_set(type_name))}})])

@storage_manager.get("/details/{item}")
async def details(item):
    """Return the details of an item."""
    print("getting details of", item)
    item = lookup(item)
    print("got details", item, "for item", item)
    if not item:
        return None
    loc = full_location(item)
    result = {'kind': item['kind'],
              'name': item.get('Name', ""),
              'barcode': item['Barcode'],
              'description': item.get('Description'),
              'nest': loc,
              'location': location_string(loc),
              'details': tidy_dictionary(item)}
    if 'Type' in item:
        result['types'] = hierarchical_type(item)
    return result

def type_attribute(typename, attr, all_types=None, default=None):
    """Return an attribute of a type."""
    if all_types is None:
        all_types = by_name(types_data())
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
    print("item_attribute on", item)
    item_dict = lookup(item)
    print("no item found")
    if item_dict is None:
        return (None, False)
    print("item kind is", item_dict['kind'])
    if attr in item_dict and item_dict[attr]:
        print(attr, "defined locally")
        return (item_dict[attr], True)
    if local_only:
        return (None, False)
    all_types = by_name(types_data())
    key = 'Name' if item_dict['kind'] == 'type' else 'Type'
    try:
        if item_dict[key] in all_types:
            return type_attribute(item_dict[key], attr, all_types=all_types)
    except KeyError:
        log.debug("Key %s not present in %s", key, item_dict)
    return (None, False)

@storage_manager.get("/attribute/{item}/{attr}")
async def attribute(item, attr):
    """FastAPI wrapper for `item_attribute`.

    The result is returned as a dictionary binding the attribute's name to
    a tuple of its value and the type that defined the value."""
    return {attr: item_attribute(item, attr)}

@storage_manager.get("/attributes/{item}/{attrs}")
async def attributes(item, attrs):
    """Return selected attributes of this item.

    The selection is given as a semicolon-separated string.

    The result is a dictionary binding attribute names to tuples of
    the value and its provenance.
    """
    item_dict = lookup(item)
    return {attr: value
            for attr in attrs.split(';')
            if (value := item_attribute(item_dict, attr))}

@storage_manager.get("/attributes_defined_by_type/{typename}")
def attributes_defined_by_type(typename):
    """Return the attributes defined by a type.
    The result format is the same as that of /attributes."""
    # definitions = {k: (v, typename) for k, v in tidy_dictionary(types_data().find_one({'Name': typename})).items()}
    definitions = tidy_dictionary(types_data().find_one({'Name': typename})).items()
    print(typename, "defines", definitions, "of type", type(definitions))
    return definitions

@storage_manager.post("/update/inventory_item")
async def update_inventory_item(payload: dict[str, Any] = Body(...)):
    item_name = payload.pop('item_name')
    inventory_data().update_one({'Name': item_name}, # TODO: identify it by barcode rather than name
                                {'$set': dict(payload.items())},
                                upsert=True)
    return {'updated': item_name}

@storage_manager.get("/contents/{location}")
async def list_contents(location, recursive:bool = False):
    """List everything stored in the given location."""
    return {'Location': location,
            'inventory': [tidy_dictionary(x)
                          for x in inventory_contents(location,
                                                      inventory_data(),
                                                      recursive)],
            'member_property': [tidy_dictionary(x)
                                for x in inventory_contents(location,
                                                            members_property_data(),
                                                            recursive)],
            'stock': [tidy_dictionary(x)
                      for x in stock_contents_at_location(location)]}

@storage_manager.get("/map")
async def map_contents(location: int=0, items=None):
    """Return data suitable for making a visual representation
    of where things are within a location.
    A collection of items to emphasize may be given."""
    # TODO: get the items within the location, and make their coordinates relative to the location
    # TODO: set the type of the resulting data
    return {}         # TODO

@storage_manager.post("/move")
async def move(item: Annotated[str, Form()],
               location: Annotated[str, Form()]):
    """Mark that the item is stored in the given location."""
    item_data = lookup(item)
    location_data = lookup(location)
    location_barcode = location_data['Barcode']
    if is_inventory(item_data['Barcode']):
        inv = inventory_data()
        if inv.find_one({'Barcode': location_barcode}): # TODO: this is sometimes failing
            inv.update_one({'Barcode': item_data['Barcode']},
                           {'$set': {'Location': int(location_barcode)}},
                           upsert=True)
            return {'item_barcode': int(item_data['Barcode']),
                    'item_name': item_data['Name'],
                    'location_barcode': int(location_barcode),
                    'location_name': location_data['Name']}
        raise HTTPException(status_code=404,
                            detail=f"Location {location} not found when storing an item")

@storage_manager.post("/delete/{item}")
async def delete_item(item: str, user: auth.AdminUser):
    """Delete an item, specified by name or barcode."""
    deledendum = lookup(item)
    if deledendum is None:
        raise HTTPException(status_code=404, detail=f"Item {item} not found for deletion")
    barcode = deledendum['Barcode']
    inventory_data().delete_one({'Barcode': barcode})
    return {'deleted': barcode}
