"""Indian states and larger cities, for spotting an address by what precedes its PIN code.

Names that are also everyday words (Puri, Anand, Gaya) are left out.
"""

_NAMES = """
andhra pradesh, arunachal pradesh, assam, bihar, chhattisgarh, goa, gujarat, haryana,
himachal pradesh, jharkhand, karnataka, kerala, madhya pradesh, maharashtra, manipur, meghalaya,
mizoram, nagaland, odisha, orissa, punjab, rajasthan, sikkim, tamil nadu, telangana, tripura,
uttar pradesh, uttarakhand, west bengal, jammu, kashmir, ladakh, puducherry, pondicherry,
chandigarh, delhi, new delhi,

mumbai, bombay, navi mumbai, thane, pune, pimpri, chinchwad, nagpur, nashik, aurangabad, solapur,
kolhapur, amravati, kalyan, dombivli, vasai, virar, bangalore, bengaluru, mysore, mysuru,
mangalore, mangaluru, hubli, dharwad, belgaum, belagavi, gulbarga, davangere, udupi, manipal,
chennai, madras, coimbatore, madurai, tiruchirappalli, trichy, salem, tirunelveli, erode, vellore,
hyderabad, secunderabad, warangal, visakhapatnam, vizag, vijayawada, guntur, nellore, tirupati,
kochi, cochin, ernakulam, thiruvananthapuram, trivandrum, kozhikode, calicut, thrissur, kollam,
kolkata, calcutta, howrah, durgapur, asansol, siliguri, noida, greater noida, gurgaon, gurugram,
faridabad, ghaziabad, meerut, agra, lucknow, kanpur, varanasi, prayagraj, allahabad, bareilly,
aligarh, moradabad, gorakhpur, mathura, jhansi, ahmedabad, surat, vadodara, baroda, rajkot,
gandhinagar, bhavnagar, jamnagar, jaipur, jodhpur, udaipur, kota, ajmer, bikaner, bhopal, indore,
gwalior, jabalpur, ujjain, raipur, bhilai, bilaspur, patna, muzaffarpur, bhagalpur, ranchi,
jamshedpur, dhanbad, bokaro, bhubaneswar, cuttack, rourkela, guwahati, dibrugarh, silchar,
shillong, imphal, aizawl, kohima, dimapur, agartala, itanagar, gangtok, dehradun, haridwar,
roorkee, haldwani, shimla, dharamshala, manali, srinagar, leh, amritsar, ludhiana, jalandhar,
patiala, mohali, panchkula, ambala, panipat, karnal, rohtak, hisar, sonipat, panaji, margao,
vasco, port blair, daman, silvassa
"""

PLACES = frozenset(" ".join(name.split()) for name in _NAMES.split(",") if name.strip())
