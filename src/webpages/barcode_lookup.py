"""Look up barcodes in public databases."""

import openfoodfacts

off = None

def get_openfoodfacts(code, flat=False):
    try:
        if not code:
            return None
        global off
        if off is None:
            off = openfoodfacts.API("cakespace.org")
        if isinstance(code, int):
            code = "%013d" % code
        info = off.product.get(code, fields=['code', 'product_name', 'generic_name', 'categories', 'allergens', 'nutriments', 'nutrition'])
        if info:
            nutriments = info['nutriments']
            nutrition = {key: str(value)+nutriments[unit_key]
                         for key, value in nutriments.items()
                         if (key.endswith('_100g')
                             and (unit_key := key.removesuffix('_100g')+'_unit') in nutriments)}
            result = {
                'code': info['code'],
                'name': info['product_name'],
                'nutrition_summary': info['nutrition_data'],
            }
            if flat:
                result = result | nutrition
            else:
                result['nutrition'] =  nutrition
            for k in ['generic_name', 'categories', 'allergens']:
                if k in info:
                    result[k] = info[k]
            return result
        return None
    except Exception as e:
        print("Could not get OFF data", e)
        return None

opf = None

PRODUCT_FIELDS = ['code', 'product_name', 'categories', 'generic_name', 'brands']

def get_openproductfacts(code):
    try:
        if not code:
            return None
        global opf
        if opf is None:
            opf = openfoodfacts.API("makespace.org", flavor=openfoodfacts.Flavor.opf)
        return opf.product.get(code, fields=PRODUCT_FIELDS)
    except Exception as e:
        print("Could not get OPF data", e)
        return None
