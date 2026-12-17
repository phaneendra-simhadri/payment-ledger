// Same rule as the API: a positive amount with at most two decimal places.
export const AMOUNT_PATTERN = '^(0|[1-9]\\d{0,15})(\\.\\d{1,2})?$'

export function isValidAmount(value) {
    return new RegExp(AMOUNT_PATTERN).test(value) && Number(value) > 0
}

export function formatMoney(amount, currency = 'INR') {
    return new Intl.NumberFormat('en-IN', { style: 'currency', currency }).format(Number(amount))
}
