"""Indian cities for the weather history load.

(name, state, latitude, longitude). Coordinates are rounded to 2 decimals: the
archive grid is about 25 km wide, so more digits change nothing.
Cities in the same grid cell as a bigger city (Noida, Thane, Howrah ...) are left out
on purpose: they would load the same numbers twice.
"""
import re

CITIES = [
    ("Mumbai", "Maharashtra", 19.08, 72.88), ("Delhi", "Delhi", 28.61, 77.21),
    ("Bengaluru", "Karnataka", 12.97, 77.59), ("Hyderabad", "Telangana", 17.39, 78.49),
    ("Ahmedabad", "Gujarat", 23.02, 72.57), ("Chennai", "Tamil Nadu", 13.08, 80.27),
    ("Kolkata", "West Bengal", 22.57, 88.36), ("Surat", "Gujarat", 21.17, 72.83),
    ("Pune", "Maharashtra", 18.52, 73.86), ("Jaipur", "Rajasthan", 26.91, 75.79),
    ("Lucknow", "Uttar Pradesh", 26.85, 80.95), ("Kanpur", "Uttar Pradesh", 26.45, 80.33),
    ("Nagpur", "Maharashtra", 21.15, 79.09), ("Indore", "Madhya Pradesh", 22.72, 75.86),
    ("Bhopal", "Madhya Pradesh", 23.26, 77.41), ("Visakhapatnam", "Andhra Pradesh", 17.69, 83.22),
    ("Patna", "Bihar", 25.59, 85.14), ("Vadodara", "Gujarat", 22.31, 73.18),
    ("Ludhiana", "Punjab", 30.90, 75.86), ("Agra", "Uttar Pradesh", 27.18, 78.01),
    ("Nashik", "Maharashtra", 20.00, 73.79), ("Meerut", "Uttar Pradesh", 28.98, 77.71),
    ("Rajkot", "Gujarat", 22.30, 70.80), ("Varanasi", "Uttar Pradesh", 25.32, 82.97),
    ("Srinagar", "Jammu and Kashmir", 34.08, 74.80), ("Aurangabad", "Maharashtra", 19.88, 75.34),
    ("Dhanbad", "Jharkhand", 23.80, 86.43), ("Amritsar", "Punjab", 31.63, 74.87),
    ("Prayagraj", "Uttar Pradesh", 25.44, 81.85), ("Ranchi", "Jharkhand", 23.34, 85.31),
    ("Gwalior", "Madhya Pradesh", 26.22, 78.18), ("Jabalpur", "Madhya Pradesh", 23.18, 79.95),
    ("Coimbatore", "Tamil Nadu", 11.02, 76.96), ("Vijayawada", "Andhra Pradesh", 16.51, 80.65),
    ("Jodhpur", "Rajasthan", 26.24, 73.02), ("Madurai", "Tamil Nadu", 9.93, 78.12),
    ("Raipur", "Chhattisgarh", 21.25, 81.63), ("Kota", "Rajasthan", 25.18, 75.84),
    ("Guwahati", "Assam", 26.14, 91.74), ("Chandigarh", "Chandigarh", 30.73, 76.78),
    ("Solapur", "Maharashtra", 17.66, 75.91), ("Hubballi", "Karnataka", 15.36, 75.12),
    ("Mysuru", "Karnataka", 12.30, 76.64), ("Tiruchirappalli", "Tamil Nadu", 10.79, 78.70),
    ("Bareilly", "Uttar Pradesh", 28.37, 79.43), ("Aligarh", "Uttar Pradesh", 27.88, 78.08),
    ("Moradabad", "Uttar Pradesh", 28.84, 78.77), ("Jalandhar", "Punjab", 31.33, 75.58),
    ("Bhubaneswar", "Odisha", 20.30, 85.82), ("Salem", "Tamil Nadu", 11.66, 78.15),
    ("Warangal", "Telangana", 17.98, 79.60), ("Guntur", "Andhra Pradesh", 16.31, 80.44),
    ("Saharanpur", "Uttar Pradesh", 29.97, 77.55), ("Gorakhpur", "Uttar Pradesh", 26.76, 83.37),
    ("Bikaner", "Rajasthan", 28.02, 73.31), ("Amravati", "Maharashtra", 20.93, 77.75),
    ("Jamshedpur", "Jharkhand", 22.80, 86.20), ("Kochi", "Kerala", 9.93, 76.27),
    ("Udaipur", "Rajasthan", 24.58, 73.71), ("Bhavnagar", "Gujarat", 21.76, 72.15),
    ("Dehradun", "Uttarakhand", 30.32, 78.03), ("Asansol", "West Bengal", 23.68, 86.98),
    ("Nanded", "Maharashtra", 19.14, 77.32), ("Kolhapur", "Maharashtra", 16.70, 74.24),
    ("Ajmer", "Rajasthan", 26.45, 74.64), ("Kalaburagi", "Karnataka", 17.33, 76.83),
    ("Jamnagar", "Gujarat", 22.47, 70.07), ("Ujjain", "Madhya Pradesh", 23.18, 75.78),
    ("Siliguri", "West Bengal", 26.73, 88.40), ("Jhansi", "Uttar Pradesh", 25.45, 78.57),
    ("Jammu", "Jammu and Kashmir", 32.73, 74.87), ("Mangaluru", "Karnataka", 12.91, 74.86),
    ("Erode", "Tamil Nadu", 11.34, 77.72), ("Belagavi", "Karnataka", 15.85, 74.50),
    ("Tirunelveli", "Tamil Nadu", 8.73, 77.70), ("Gaya", "Bihar", 24.80, 85.00),
    ("Jalgaon", "Maharashtra", 21.01, 75.56), ("Thiruvananthapuram", "Kerala", 8.52, 76.94),
    ("Kozhikode", "Kerala", 11.26, 75.78), ("Thrissur", "Kerala", 10.53, 76.21),
    ("Puducherry", "Puducherry", 11.93, 79.83), ("Shimla", "Himachal Pradesh", 31.10, 77.17),
    ("Panaji", "Goa", 15.50, 73.83), ("Imphal", "Manipur", 24.82, 93.94),
    ("Shillong", "Meghalaya", 25.58, 91.89), ("Agartala", "Tripura", 23.83, 91.28),
    ("Aizawl", "Mizoram", 23.73, 92.72), ("Gangtok", "Sikkim", 27.34, 88.61),
    ("Itanagar", "Arunachal Pradesh", 27.08, 93.61), ("Kohima", "Nagaland", 25.67, 94.11),
    ("Leh", "Ladakh", 34.16, 77.58), ("Port Blair", "Andaman and Nicobar", 11.62, 92.73),
    ("Sambalpur", "Odisha", 21.47, 83.97), ("Rourkela", "Odisha", 22.26, 84.85),
    ("Bilaspur", "Chhattisgarh", 22.08, 82.14), ("Anantapur", "Andhra Pradesh", 14.68, 77.60),
    ("Nellore", "Andhra Pradesh", 14.44, 79.99), ("Kurnool", "Andhra Pradesh", 15.83, 78.04),
    ("Tirupati", "Andhra Pradesh", 13.63, 79.42), ("Nizamabad", "Telangana", 18.67, 78.09),
    ("Ballari", "Karnataka", 15.14, 76.92), ("Thanjavur", "Tamil Nadu", 10.79, 79.14),
    ("Vellore", "Tamil Nadu", 12.92, 79.13), ("Muzaffarpur", "Bihar", 26.12, 85.39),
    ("Bhagalpur", "Bihar", 25.24, 86.97), ("Sikar", "Rajasthan", 27.61, 75.14),
    ("Alwar", "Rajasthan", 27.55, 76.60), ("Karnal", "Haryana", 29.69, 76.99),
    ("Rohtak", "Haryana", 28.89, 76.61), ("Hisar", "Haryana", 29.15, 75.72),
    ("Patiala", "Punjab", 30.34, 76.39), ("Bathinda", "Punjab", 30.21, 74.95),
    ("Haridwar", "Uttarakhand", 29.95, 78.16), ("Mathura", "Uttar Pradesh", 27.49, 77.67),
    ("Rewa", "Madhya Pradesh", 24.53, 81.30), ("Sagar", "Madhya Pradesh", 23.84, 78.74),
    ("Latur", "Maharashtra", 18.40, 76.56), ("Akola", "Maharashtra", 20.71, 77.00),
    ("Junagadh", "Gujarat", 21.52, 70.46), ("Bhuj", "Gujarat", 23.25, 69.67),
    ("Barmer", "Rajasthan", 25.75, 71.39), ("Sri Ganganagar", "Rajasthan", 29.92, 73.88),
    ("Jaisalmer", "Rajasthan", 26.92, 70.90),
]


def slugify(name):
    """'Port Blair' -> 'port_blair'. Safe in a folder name, a Hive partition and an Athena column value."""
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def city_list(limit=None):
    """List of dicts with slug, name, state, lat, lon. `limit` keeps the first N (the biggest cities come first)."""
    items = [{"slug": slugify(n), "name": n, "state": s, "lat": la, "lon": lo} for n, s, la, lo in CITIES]
    return items[:limit] if limit else items
