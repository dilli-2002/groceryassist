select
    refunds.refund_id,
    complaints.order_id,
    complaints.category as complaint_category,
    refunds.amount,
    refunds.status,
    refunds.decided_by,
    refunds.requested_at
from {{ source('store', 'refunds') }} as refunds
inner join {{ source('store', 'complaints') }} as complaints using (complaint_id)
