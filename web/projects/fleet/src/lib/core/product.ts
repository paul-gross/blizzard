/** The product's name as it reads in prose and to assistive technology. */
const PRODUCT_NAME = 'Winter Fleet';

/** Which half of the product a web surface belongs to. */
export type ProductRole = 'hub' | 'runner';

/** The product and role together, the accessible name of a shell whose visible mark may be compact. */
export function productLabel(role: ProductRole): string {
  return `${PRODUCT_NAME} ${role}`;
}
