
from fastapi import APIRouter, HTTPException, Depends

from database import get_admin_supabase, supabase

from auth import get_authenticated_user

from schemas.product import ProductCreate

from datetime import datetime, timezone


router = APIRouter()


# ============================================================
# CREATE PRODUCT LISTING
#
# POST /products
#
# Supports:
#
# Farmer:
#   seller_type = farmer
#   product_type = produce
#
# Supplier:
#   seller_type = supplier
#   product_type = supply
# ============================================================

@router.post("/products")
async def create_product(
    product: ProductCreate,
    user=Depends(get_authenticated_user),
):

    # ========================================================
    # DETERMINE SELLER
    # ========================================================

    seller_id = (
        product.seller_id
        or product.farmer_id
    )

    if not seller_id:

        raise HTTPException(
            status_code=400,
            detail="Seller ID is required"
        )


    # ========================================================
    # VERIFY SELLER OWNERSHIP
    # ========================================================

    if str(user.id) != str(seller_id):

        raise HTTPException(
            status_code=403,
            detail=(
                "You can only create listings "
                "for your own account."
            ),
        )


    seller_type = (
        product.seller_type
        or "farmer"
    )

    product_type = (
        product.product_type
        or "produce"
    )

    # Normalize values

    seller_type = seller_type.lower().strip()

    product_type = product_type.lower().strip()


    # ========================================================
    # FARMER COMPATIBILITY
    # ========================================================

    # Existing farmer requests may only send:
    #
    # farmer_id = farmer's user ID
    #
    # We preserve that behavior.

    farmer_id = product.farmer_id

    if seller_type == "farmer":

        if not farmer_id:

            farmer_id = seller_id


    # ========================================================
    # SUPPLIER COMPATIBILITY
    # ========================================================

    # Suppliers do not use farmer_id.

    if seller_type == "supplier":

        farmer_id = None


    # ========================================================
    # VALIDATE SELLER TYPE
    # ========================================================

    if seller_type not in [
        "farmer",
        "supplier"
    ]:

        raise HTTPException(
            status_code=400,
            detail=(
                "Invalid seller type. "
                "Use farmer or supplier."
            )
        )


    # ========================================================
    # VALIDATE PRODUCT TYPE
    # ========================================================

    allowed_product_types = [

        "produce",

        "seed",

        "fertilizer",

        "pesticide",

        "equipment",

        "other_input",

        "supply"

    ]

    if product_type not in allowed_product_types:

        raise HTTPException(
            status_code=400,
            detail=(
                "Invalid product type. "
                "Use produce, seed, fertilizer, "
                "pesticide, equipment, "
                "other_input, or supply."
            )
        )


    # ========================================================
    # SELLER / PRODUCT COMPATIBILITY
    # ========================================================

    # Farmers currently sell produce.

    if (
        seller_type == "farmer"
        and product_type != "produce"
    ):

        raise HTTPException(
            status_code=400,
            detail=(
                "Farmers can currently list "
                "produce only."
            )
        )


    # Suppliers sell farm supplies.

    if (
        seller_type == "supplier"
        and product_type != "supply"
    ):

        raise HTTPException(
            status_code=400,
            detail=(
                "Suppliers must list "
                "farm supplies using "
                "product_type='supply'."
            )
        )


    # ========================================================
    # VALIDATE QUANTITY
    # ========================================================

    if product.quantity <= 0:

        raise HTTPException(
            status_code=400,
            detail="Quantity must be greater than zero."
        )


    # ========================================================
    # VALIDATE PRICE
    # ========================================================

    if product.price_per_unit <= 0:

        raise HTTPException(
            status_code=400,
            detail="Price must be greater than zero."
        )


    # ========================================================
    # SUPPLIER PRODUCT NAME
    # ========================================================

    # For suppliers, product_name should normally be
    # available.
    #
    # We keep crop as the compatibility field.

    product_name = (
        product.product_name
        or product.crop
    )


    # ========================================================
    # STATUS
    # ========================================================

    status = (
        product.status
        or "available"
    )

    status = status.lower().strip()

    allowed_statuses = [

        "available",

        "sold",

        "unavailable"

    ]

    if status not in allowed_statuses:

        raise HTTPException(
            status_code=400,
            detail=(
                "Invalid product status. "
                "Use available, sold, "
                "or unavailable."
            )
        )


    # ========================================================
    # VALIDATE PRODUCT IMAGES
    # ========================================================

    # Keep image_url for backward compatibility.
    # Store the complete gallery in image_urls.
    # The maximum number of distinct images is five.

    primary_image_url = (
        product.image_url.strip()
        if product.image_url and product.image_url.strip()
        else None
    )

    image_urls = []

    for url in (product.image_urls or []):

        if not url or not url.strip():

            continue

        cleaned_url = url.strip()

        # Preserve order and avoid duplicate gallery entries.

        if cleaned_url not in image_urls:

            image_urls.append(cleaned_url)

    # Include the primary image in the gallery.

    if primary_image_url:

        if primary_image_url in image_urls:

            image_urls.remove(primary_image_url)

        image_urls.insert(
            0,
            primary_image_url
        )

    # Reject listings containing more than five distinct images.

    if len(image_urls) > 5:

        raise HTTPException(
            status_code=400,
            detail="A product can have a maximum of five images."
        )

    # Keep the primary image consistent with the gallery.

    if image_urls:

        primary_image_url = image_urls[0]


    # ========================================================
    # CREATE PRODUCT DATA
    # ========================================================

    product_data = {

        # ====================================================
        # EXISTING FARMER ARCHITECTURE
        # ====================================================

        "farmer_id":
            farmer_id,


        # ====================================================
        # UNIVERSAL SELLER ARCHITECTURE
        # ====================================================

        "seller_id":
            seller_id,

        "seller_type":
            seller_type,

        "product_type":
            product_type,


        # ====================================================
        # PRODUCT INFORMATION
        # ====================================================

        "crop":
            product.crop,

        "product_name":
            product_name,

        "description":
            product.description,


        # ====================================================
        # FARM SUPPLIES INFORMATION
        # ====================================================

        "category":
            product.category,

        "brand":
            product.brand,
        "recommendation_tags":
            product.recommendation_tags or {},

        "availability":
            product.availability or "in_stock",

        "rating":
            product.rating or 0,

        "supplier_location":
            product.supplier_location,


        # ====================================================
        # INVENTORY
        # ====================================================

        "quantity":
            product.quantity,

        "unit":
            product.unit,


        # ====================================================
        # PRICE
        # ====================================================

        "price_per_unit":
            product.price_per_unit,


        # ====================================================
        # LOCATION
        # ====================================================

        "region":
            product.region,


        # ====================================================
        # IMAGES
        # ====================================================

        # Primary image retained for backward compatibility.

        "image_url":
            primary_image_url,

        # Full product gallery.

        "image_urls":
            image_urls or None,

        # Optional product demonstration video.
        "video_url":
            product.video_url.strip()
            if product.video_url and product.video_url.strip()
            else None,

        # ====================================================
        # PRODUCT STATUS
        # ====================================================

        "status":
            status,


        # ====================================================
        # AI MARKET INTELLIGENCE
        # ====================================================

        "predicted_price":
            product.predicted_price,

        "ai_recommendation":
            product.ai_recommendation,


        # ====================================================
        # TIMESTAMP
        # ====================================================

        "created_at":
            datetime.utcnow().isoformat()
    }


    # ========================================================
    # INSERT INTO SUPABASE
    # ========================================================

    try:

        response = (

            supabase

            .table("products")

            .insert(product_data)

            .execute()

        )

        if not response.data:

            raise HTTPException(
                status_code=500,
                detail="Product could not be created."
            )


        # ====================================================
        # RESPONSE
        # ====================================================

        return {

            "message":
                "Product listed successfully",

            "product":
                response.data[0]

        }


    except HTTPException:

        raise


    except Exception as e:

        raise HTTPException(

            status_code=500,

            detail=str(e)

        )


# ============================================================
# GET AVAILABLE PRODUCTS
#
# GET /products
#
# Returns all available marketplace products.
# ============================================================

@router.get("/products")
async def get_products():

    try:

        response = (

            supabase

            .table("products")

            .select("*")

            .eq(
                "status",
                "available"
            )

            .order(
                "created_at",
                desc=True
            )

            .execute()

        )

        return response.data


    except Exception as e:

        raise HTTPException(

            status_code=500,

            detail=str(e)

        )


# ============================================================
# GET PRODUCE PRODUCTS
#
# GET /products/produce
#
# Farmer marketplace.
# ============================================================

@router.get("/products/produce")
async def get_produce_products():

    try:

        response = (

            supabase

            .table("products")

            .select("*")

            .eq(
                "status",
                "available"
            )

            .eq(
                "product_type",
                "produce"
            )

            .order(
                "created_at",
                desc=True
            )

            .execute()

        )

        return response.data


    except Exception as e:

        raise HTTPException(

            status_code=500,

            detail=str(e)

        )


# ============================================================
# GET FARM SUPPLIES
#
# GET /products/supplies
#
# Public farm-supplies marketplace.
#
# Includes active paid promotions.
# Promoted products appear first.
# ============================================================

@router.get("/products/supplies")
async def get_farm_supplies():

    try:

        # ====================================================
        # GET AVAILABLE FARM SUPPLIES
        # ====================================================

        products_response = (

            supabase

            .table("products")

            .select("*")

            .eq(
                "status",
                "available"
            )

            .eq(
                "product_type",
                "supply"
            )

            .order(
                "created_at",
                desc=True
            )

            .execute()

        )

        products = (
            products_response.data
            or []
        )


        # ====================================================
        # GET ACTIVE PAID PROMOTIONS
        # ====================================================

        now = (
            datetime.utcnow().isoformat()
            + "Z"
        )


        promotions_response = (

            supabase

            .table("product_promotions")

            .select("*")

            .eq(
                "status",
                "active"
            )

            .in_(
                "payment_status",
                ["paid", "included"]
            )

            .lte(
                "starts_at",
                now
            )

            .gt(
                "expires_at",
                now
            )

            .execute()

        )

        promotions = (
            promotions_response.data
            or []
        )


        # ====================================================
        # CREATE PROMOTION LOOKUP
        # ====================================================

        promotion_map = {

            promotion["product_id"]:
                promotion

            for promotion in promotions

        }


        # ====================================================
        # ATTACH PROMOTION INFORMATION
        # ====================================================

        promoted_products = []

        normal_products = []


        for product in products:

            product_id = product.get("id")

            promotion = (
                promotion_map.get(
                    product_id
                )
            )


            # =================================================
            # DEFAULT MARKETPLACE PROMOTION DATA
            # =================================================

            product["is_promoted"] = False

            product["original_price"] = (
                product.get(
                    "price_per_unit"
                )
            )

            product["promoted_price"] = None

            product["discount_percentage"] = None

            product["promotion_expires_at"] = None

            product["promotion_id"] = None


            # =================================================
            # ACTIVE PROMOTION
            # =================================================

            if promotion:

                product["is_promoted"] = True

                product["original_price"] = (
                    promotion.get(
                        "original_price"
                    )
                )

                product["promoted_price"] = (
                    promotion.get(
                        "promoted_price"
                    )
                )

                product["discount_percentage"] = (
                    promotion.get(
                        "discount_percentage"
                    )
                )

                product["promotion_expires_at"] = (
                    promotion.get(
                        "expires_at"
                    )
                )

                product["promotion_id"] = (
                    promotion.get(
                        "id"
                    )
                )


                promoted_products.append(
                    product
                )

            else:

                normal_products.append(
                    product
                )


        # ====================================================
        # PROMOTED PRODUCTS FIRST
        # ====================================================

        return (
            promoted_products
            + normal_products
        )


    except Exception as e:

        raise HTTPException(

            status_code=500,

            detail=str(e)

        )


# ============================================================
# GET FARMER PRODUCTS
#
# GET /products/farmer/{farmer_id}
#
# Farmer's own listings.
# ============================================================

@router.get("/products/farmer/{farmer_id}")
async def farmer_products(
    farmer_id: str,
    user=Depends(get_authenticated_user),
):

    # ========================================================
    # VERIFY FARMER OWNERSHIP
    # ========================================================

    if str(user.id) != str(farmer_id):

        raise HTTPException(
            status_code=403,
            detail=(
                "You can only access "
                "your own product listings."
            ),
        )


    try:

        response = (

            supabase

            .table("products")

            .select("*")

            .eq(
                "farmer_id",
                farmer_id
            )

            .eq(
                "seller_type",
                "farmer"
            )

            .order(
                "created_at",
                desc=True
            )

            .execute()

        )

        return response.data


    except Exception as e:

        raise HTTPException(

            status_code=500,

            detail=str(e)

        )


# ============================================================
# GET SUPPLIER PRODUCTS
#
# GET /products/supplier/{supplier_id}
#
# Supplier's own farm-supply listings.
# ============================================================

@router.get("/products/supplier/{supplier_id}")
async def supplier_products(
    supplier_id: str,
    user=Depends(get_authenticated_user),
):

    # ========================================================
    # VERIFY SUPPLIER OWNERSHIP
    # ========================================================

    if str(user.id) != str(supplier_id):

        raise HTTPException(
            status_code=403,
            detail=(
                "You can only access "
                "your own product listings."
            ),
        )


    try:

        response = (

            supabase

            .table("products")

            .select("*")

            .eq(
                "seller_id",
                supplier_id
            )

            .eq(
                "seller_type",
                "supplier"
            )

            .order(
                "created_at",
                desc=True
            )

            .execute()

        )

        return response.data


    except Exception as e:

        raise HTTPException(

            status_code=500,

            detail=str(e)

        )


# ============================================================
# GET SINGLE PRODUCT
#
# GET /products/{product_id}
# ============================================================

@router.get("/products/{product_id}")
async def get_product(
    product_id: str
):

    try:

        response = (

            supabase

            .table("products")

            .select("*")

            .eq(
                "id",
                product_id
            )

            .execute()

        )


        if not response.data:

            raise HTTPException(

                status_code=404,

                detail="Product not found"

            )


        return response.data[0]


    except HTTPException:

        raise


    except Exception as e:

        raise HTTPException(

            status_code=500,

            detail=str(e)

        )


# ============================================================
# DELETE PRODUCT
#
# DELETE /products/{product_id}
#
# Only the product owner can delete the listing.
# ============================================================

@router.delete("/products/{product_id}")
async def delete_product(
    product_id: str,
    user=Depends(get_authenticated_user),
):

    try:

        # ====================================================
        # GET PRODUCT
        # ====================================================

        product_response = (

            supabase

            .table("products")

            .select("*")

            .eq(
                "id",
                product_id
            )

            .limit(1)

            .execute()

        )


        if not product_response.data:

            raise HTTPException(

                status_code=404,

                detail="Product not found"

            )


        product = product_response.data[0]


        # ====================================================
        # DETERMINE PRODUCT OWNER
        # ====================================================

        owner_id = (

            product.get("seller_id")

            or product.get("farmer_id")

        )


        # ====================================================
        # VERIFY PRODUCT OWNER
        # ====================================================

        if not owner_id:

            raise HTTPException(

                status_code=500,

                detail=(
                    "Product owner information "
                    "is missing."
                )

            )


        if str(user.id) != str(owner_id):

            raise HTTPException(

                status_code=403,

                detail=(
                    "You can only delete "
                    "your own product listings."
                )

            )

        locked_promotion = (
            get_admin_supabase()
            .table("product_promotions")
            .select("id")
            .eq("product_id", product_id)
            .eq("seller_id", str(user.id))
            .eq("promotion_source", "subscription")
            .eq("payment_status", "included")
            .eq("status", "active")
            .or_(
                "expires_at.is.null,"
                f"expires_at.gt.{datetime.now(timezone.utc).isoformat()}"
            )
            .limit(1)
            .execute()
        )
        if locked_promotion.data:
            raise HTTPException(
                status_code=409,
                detail="This product has a locked included promotion and cannot be deleted until it expires.",
            )

        # ====================================================
        # DELETE PRODUCT
        # ====================================================

        response = (

            supabase

            .table("products")

            .delete()

            .eq(
                "id",
                product_id
            )

            .execute()

        )


        if not response.data:

            raise HTTPException(

                status_code=404,

                detail="Product could not be deleted."

            )


        return {

            "message":
                "Product deleted successfully",

            "product":
                response.data[0]

        }


    except HTTPException:

        raise


    except Exception as e:

        raise HTTPException(

            status_code=500,

            detail=str(e)

        )
