"""Location handling for the storage manager."""

from . import assets_database
from . import utils

def direct_contents(location_barcode, collection):
    """Return a list of things that have the given barcode as their location."""
    return list(utils.tidy_dictionary(d)
                for d in collection.find({'Location': location_barcode}))

def set_location(location_id, barcode):
    """Set the location of an item."""
    assets_database.inventory_data().update(
        {'Barcode': barcode},
        # force this one to its numeric form
        {'Location': int(assets_database.lookup(location_id)['Barcode'])},
        upsert=True)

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

    contents = direct_contents(assets_database.lookup(location)['Barcode'], collection)
    if recursive:
        for entry in contents:
            add_contents(entry, collection)
    return contents

def fill_out_location(location_name):
    """Fill out an immediate location with its surrounding locations.
    The result is a list of item dictionaries, starting with the most immediately enclosing."""
    if location_name in (0, "0", "", None):
        return []
    typedefs = assets_database.types_by_name()
    result = []
    countdown = 8               # in case of looping types
    while (item := assets_database.lookup(location_name)):
        print("filling out location:", location_name, "with item", item, "of kind", item['kind'])
        if item['kind'] != 'inventory':
            # we have hit an unknown location (0) (should be with kind
            # == 'new_inventory'), so that's the end of the hierarchy
            print("end of location hierarchy")
            break
        item['Preposition'] = typedefs[item['Type']].get('Preposition', "at")
        location_name = item['Location']
        result.append(utils.tidy_dictionary(item))
        countdown -= 1
        if countdown == 0:
            break
    return result

def full_location(item):
    """Return the full hierarchical location data for an item.
    The item may be given as a barcode, name, or dictionary."""
    item = assets_database.lookup(item)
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
