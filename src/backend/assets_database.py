"""Database handling for the storage manager."""

import urllib

import decouple
import pymongo

from fastapi import HTTPException

from . import utils

def next_dummy_barcode():
    """Return the next dummy barcode."""
    return int(inventory_data().find({}).sort({'Barcode' : -1}).next()['Barcode']) + 1

def name_to_id(name):
    """Return the barcode of the item with the given name."""
    item = inventory_data().find_one({'Name': name})
    if item is None:
        raise HTTPException(status_code=404, detail=f"Item {name} not found")
    return int(item['Barcode'])

def id_to_name(barcode):
    """Return the name of an item with the given barcode."""
    return inventory_data().find_one({'Barcode': barcode})['Name']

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

def types_by_name():
    """Return all the types, as a dictionary indexed by type name."""
    return utils.by_name(types_data())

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

    if utils.is_barcode(name_or_barcode):
        barcode = utils.normalise_barcode(name_or_barcode)
        if int(barcode.removeprefix("0").removeprefix(utils.INVENTORY_SHORT_PREFIX)) == 0:
            return {
                'kind': 'inventory',
                'Barcode': barcode,
                'Name': "The outside world",
                'Type': 'room',
                'Preposition': 'in',
                'Description': "The location of top-level items.",
                'Location': barcode,
            }
        is_inv = utils.is_inventory(barcode)
        is_memprop = utils.is_member_property(barcode)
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
        print("lookup found", name_or_barcode, "in inventory names")
        return mark_kind(item, 'inventory')

    # look in stock_types before we look in stock (which is just the levels)
    if (item := stock_types_data().find_one({'Name': name_or_barcode})):
        print("lookup found", name_or_barcode, "in stock types")
        return mark_kind(item, 'stocktype')

    if (item := stock_data().find_one({'Name': name_or_barcode})):
        return mark_kind(item, 'stock')

    if (item := types_data().find_one({'Name': name_or_barcode})):
        return mark_kind(item, 'type')

    # We don't want things in the description field to shadow more
    # specific matches; also, regex searches are slower, as they can't
    # use an index.

    if (item := inventory_data().find_one({'Description': {'$regex': str(name_or_barcode)}})):
        return mark_kind(item, 'inventory')

    if (item := types_data().find_one({'Description': {'$regex': str(name_or_barcode)}})):
        return mark_kind(item, 'type')

    if (item := stock_types_data().find_one({'Description': {'$regex': str(name_or_barcode)}})):
        return mark_kind(item, 'stocktype')

    return None
