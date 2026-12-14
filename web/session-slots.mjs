export const DEFAULT_SLOTS = 5;
export const MAX_SLOTS = 24;
export const MAX_MODELS = 12;

export function slotCapacity(pitboxes) {
  return Number.isInteger(pitboxes) && pitboxes > 0 ? Math.min(pitboxes, MAX_SLOTS) : MAX_SLOTS;
}

export function legacySlots(cars, drivers) {
  if (!cars.length) return {};
  return Object.fromEntries(cars.map((car, index) => [
    car, Math.floor(drivers / cars.length) + Number(index < drivers % cars.length),
  ]));
}

// Counts stay explicit: fitting never adds capacity or removes selected models.
export function fitSlots(cars, requested, capacity, edited = null) {
  const requestedCount = (car) => Object.hasOwn(requested, car) ? requested[car] : DEFAULT_SLOTS;
  const slots = Object.fromEntries(cars.map((car) => [car, requestedCount(car)]));
  if (cars.length > MAX_MODELS) throw new Error(`Select at most ${MAX_MODELS} car models.`);
  if (cars.length > capacity) throw new Error(`This layout needs at least ${cars.length} pits for these cars.`);
  if (cars.some((car) => !Number.isSafeInteger(slots[car]) || slots[car] < 1)) {
    throw new Error("Use a whole number of at least 1 for each car.");
  }
  // Bound very large requests before the one-slot-at-a-time balancing pass.
  for (const car of cars) slots[car] = Math.min(slots[car], capacity - cars.length + 1);
  let excess = cars.reduce((total, car) => total + slots[car], 0) - capacity;
  while (excess > 0) {
    let largest = null;
    for (const car of cars) {
      if (car !== edited && slots[car] > 1 && (largest === null || slots[car] >= slots[largest])) largest = car;
    }
    if (largest === null) throw new Error("There is no room for another slot.");
    slots[largest] -= 1;
    excess -= 1;
  }
  const adjustments = cars.filter((car) => slots[car] !== requestedCount(car))
    .map((car) => ({car, before: requestedCount(car), after: slots[car]}));
  return {slots, adjustments};
}
