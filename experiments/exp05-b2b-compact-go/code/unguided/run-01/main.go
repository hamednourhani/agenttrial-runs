package main

import (
	"bufio"
	"encoding/json"
	"io"
	"os"
	"strings"
)

// response is the single JSON object written per input line.
type response struct {
	OK    bool         `json:"ok"`
	Data  any          `json:"data,omitempty"`
	Error *errorDetail `json:"error,omitempty"`
}

type errorDetail struct {
	Code    string `json:"code"`
	Message string `json:"message"`
}

func main() {
	in := bufio.NewReaderSize(os.Stdin, 64*1024)
	out := bufio.NewWriter(os.Stdout)

	st := newState()

	for {
		line, err := in.ReadString('\n')
		if len(strings.TrimSpace(line)) > 0 {
			resp := handleLine(st, line)
			b, merr := json.Marshal(resp)
			if merr != nil {
				b = []byte(`{"ok":false,"error":{"code":"INTERNAL_ERROR","message":"failed to encode response"}}`)
			}
			out.Write(b)
			out.WriteByte('\n')
			out.Flush()
		}
		if err != nil {
			if err == io.EOF {
				break
			}
			break
		}
	}
	out.Flush()
}

func handleLine(st *State, line string) response {
	m, perr := parseRequestObject(line)
	if perr != nil {
		return errResponse("BAD_REQUEST", perr.Error())
	}

	opVal, ok := m["op"]
	if !ok {
		return errResponse("BAD_REQUEST", `missing required field: "op"`)
	}
	op, ok := opVal.(string)
	if !ok {
		return errResponse("BAD_REQUEST", `field "op" must be a string`)
	}

	data, aerr := dispatch(st, op, reqMap(m))
	if aerr != nil {
		return errResponse(aerr.Code, aerr.Message)
	}
	return response{OK: true, Data: data}
}

func errResponse(code, message string) response {
	return response{OK: false, Error: &errorDetail{Code: code, Message: message}}
}

func dispatch(st *State, op string, r reqMap) (any, *apiErr) {
	switch op {
	// Part 1: core domain setup & UOM conversion
	case "register_supplier":
		return st.registerSupplier(r)
	case "register_dc":
		return st.registerDC(r)
	case "register_store":
		return st.registerStore(r)
	case "register_sku":
		return st.registerSKU(r)
	case "convert_uom":
		return st.convertUOM(r)
	case "get_entity":
		return st.getEntity(r)

	// Part 2: append-only stock ledger
	case "stock_in":
		return st.stockIn(r)
	case "stock_out":
		return st.stockOut(r)
	case "get_balance":
		return st.getBalance(r)
	case "export_ledger":
		return st.exportLedger(r)

	// Part 3: store replenishment PO submission engine
	case "submit_po":
		return st.submitPO(r)
	case "get_po":
		return st.getPO(r)

	// Part 4: inbound supplier receiving
	case "create_supplier_po":
		return st.createSupplierPO(r)
	case "acknowledge_supplier_po":
		return st.acknowledgeSupplierPO(r)
	case "receive_supplier_goods":
		return st.receiveSupplierGoods(r)

	// Part 5: WMS shipment event ingestion & idempotency
	case "ingest_wms_dispatch":
		return st.ingestWMSDispatch(r)

	default:
		return nil, &apiErr{Code: "UNKNOWN_OP", Message: "unknown operation: " + op}
	}
}
