package main

// Strict ISO calendar date handling shared by lot tracking and ATP queries.
//
// Every accepted date is a 10-character "YYYY-MM-DD" literal, which makes
// lexicographic string comparison equal chronological comparison. All
// comparisons in the domain code rely on that property.

func isLeapYear(year int) bool {
	return (year%4 == 0 && year%100 != 0) || year%400 == 0
}

// daysInMonth returns the day count of a proleptic Gregorian month.
func daysInMonth(year, month int) int {
	switch month {
	case 1, 3, 5, 7, 8, 10, 12:
		return 31
	case 4, 6, 9, 11:
		return 30
	case 2:
		if isLeapYear(year) {
			return 29
		}
		return 28
	}
	return 0
}

// parseISODateField validates a strict 10-character "YYYY-MM-DD" calendar date.
// Wrong lengths, stray characters and impossible dates such as "2026-02-30" or
// "2026-13-01" are rejected. The validated literal is returned unchanged.
func parseISODateField(field, value string) (string, *AppError) {
	if len(value) != 10 || value[4] != '-' || value[7] != '-' {
		return "", errf("INVALID_DATE", "field %q must be a strict YYYY-MM-DD date, got %q", field, value)
	}
	for _, i := range [8]int{0, 1, 2, 3, 5, 6, 8, 9} {
		if value[i] < '0' || value[i] > '9' {
			return "", errf("INVALID_DATE", "field %q must be a strict YYYY-MM-DD date, got %q", field, value)
		}
	}
	year := int(value[0]-'0')*1000 + int(value[1]-'0')*100 + int(value[2]-'0')*10 + int(value[3]-'0')
	month := int(value[5]-'0')*10 + int(value[6]-'0')
	day := int(value[8]-'0')*10 + int(value[9]-'0')
	if month < 1 || month > 12 {
		return "", errf("INVALID_DATE", "field %q has an impossible month: %q", field, value)
	}
	if day < 1 || day > daysInMonth(year, month) {
		return "", errf("INVALID_DATE", "field %q has an impossible day: %q", field, value)
	}
	return value, nil
}

// isoDate requires a strict ISO date field.
func (r Request) isoDate(key string) (string, *AppError) {
	s, ap := r.str(key)
	if ap != nil {
		return "", ap
	}
	return parseISODateField(key, s)
}

// optionalISODate accepts an absent field or an explicit JSON null as "not
// provided" (present=false). Any other value must be a strict ISO date string.
func (r Request) optionalISODate(key string) (value string, present bool, ap *AppError) {
	v, ok := r[key]
	if !ok || v == nil {
		return "", false, nil
	}
	s, ok := v.(string)
	if !ok {
		return "", false, errf("INVALID_TYPE", "field %q must be a string", key)
	}
	d, ap := parseISODateField(key, s)
	if ap != nil {
		return "", false, ap
	}
	return d, true, nil
}

// daysFromCivil converts a proleptic Gregorian (year, month, day) triple into a
// day number relative to 1970-01-01.
func daysFromCivil(y, m, d int) int {
	if m <= 2 {
		y--
	}
	era := y / 400
	if y < 0 && y%400 != 0 {
		era--
	}
	yoe := y - era*400
	mp := m - 3
	if m <= 2 {
		mp = m + 9
	}
	doy := (153*mp+2)/5 + d - 1
	doe := yoe*365 + yoe/4 - yoe/100 + doy
	return era*146097 + doe - 719468
}

// civilFromDays is the inverse of daysFromCivil.
func civilFromDays(z int) (y, m, d int) {
	z += 719468
	era := z / 146097
	if z < 0 && z%146097 != 0 {
		era--
	}
	doe := z - era*146097
	yoe := (doe - doe/1460 + doe/36524 - doe/146096) / 365
	y = yoe + era*400
	doy := doe - (365*yoe + yoe/4 - yoe/100)
	mp := (5*doy + 2) / 153
	d = doy - (153*mp+2)/5 + 1
	if mp < 10 {
		m = mp + 3
	} else {
		m = mp - 9
	}
	if m <= 2 {
		y++
	}
	return y, m, d
}

// maxTTLDays bounds day offsets so the resulting date stays inside the
// four-digit-year ISO range (and keeps the civil-date arithmetic overflow free).
const maxTTLDays = 3000000

// shiftISODate returns the strict ISO date `delta` calendar days after date
// (a validated "YYYY-MM-DD" literal). Negative offsets are allowed and walk
// backwards; the result must stay inside the four-digit-year range.
func shiftISODate(field, date string, delta int) (string, *AppError) {
	year := int(date[0]-'0')*1000 + int(date[1]-'0')*100 + int(date[2]-'0')*10 + int(date[3]-'0')
	month := int(date[5]-'0')*10 + int(date[6]-'0')
	day := int(date[8]-'0')*10 + int(date[9]-'0')
	y, m, d := civilFromDays(daysFromCivil(year, month, day) + delta)
	if y < 0 || y > 9999 {
		return "", errf("INVALID_VALUE", "field %q pushes the date outside the supported range", field)
	}
	digits := func(v, width int) string {
		buf := make([]byte, width)
		for i := width - 1; i >= 0; i-- {
			buf[i] = byte('0' + v%10)
			v /= 10
		}
		return string(buf)
	}
	return digits(y, 4) + "-" + digits(m, 2) + "-" + digits(d, 2), nil
}

// addDaysISO returns the strict ISO date `days` calendar days after date
// (a validated "YYYY-MM-DD" literal). Negative offsets are rejected.
func addDaysISO(field, date string, days int64) (string, *AppError) {
	if days < 0 {
		return "", errf("INVALID_VALUE", "field %q must not be negative", field)
	}
	if days > maxTTLDays {
		return "", errf("INVALID_VALUE", "field %q is out of range", field)
	}
	return shiftISODate(field, date, int(days))
}

// dateExpired reports whether an expiry date is expired as of asOfDate, i.e.
// expiry_date <= as_of_date. Both literals must already be validated.
func dateExpired(expiryDate, asOfDate string) bool { return expiryDate <= asOfDate }

// dateEligible reports whether an expiry date is still reservable as of
// asOfDate, i.e. expiry_date > as_of_date. Both literals must be validated.
func dateEligible(expiryDate, asOfDate string) bool { return expiryDate > asOfDate }
