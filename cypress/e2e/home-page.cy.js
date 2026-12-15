/// <reference types="cypress" />

// Decode the raw multipart/form-data body of an intercepted request and
// return the value of the named form field (null if not present)
function multipartField (request, name) {
  const text = new TextDecoder().decode(new Uint8Array(request.body))
  const marker = `name="${name}"`
  const markerIdx = text.indexOf(marker)
  if (markerIdx === -1) return null
  const start = text.indexOf('\r\n\r\n', markerIdx) + 4
  const end = text.indexOf('\r\n', start)
  return text.slice(start, end)
}

describe('Home Page', () => {
  beforeEach(() => {
    cy.visit('/')
  })

  it('displays the BIBRA title', () => {
    cy.get('h1').should('contain', 'BIBRA')
  })

  it('fetches and displays the API version', () => {
    // Wait for the version to be fetched and displayed
    cy.get('#version')
      .should('not.contain', 'Loading...')
      .invoke('text')
      .should('match', /\d+\.\d+\.\d+/)
  })

  it('has a working API documentation link', () => {
    cy.get('.api-link').click()
    cy.url().should('include', '/docs')
  })

  it('fetches projects', () => {
    // Check that correct number of projects is found
    cy.get('#select-method option').should('have.length', 3)
    // Check that correct projects are fetched
    cy.get('#select-method option').eq(0).invoke('text').should('contain', 'GreyLitLM project')
    cy.get('#select-method option').eq(1).invoke('text').should('contain', 'NuExtract project')
    cy.get('#select-method option').eq(2).invoke('text').should('contain', 'Dummy project')
  })

  it('shows the project default pages on load', () => {
    // All projects in the test config use the default page set
    cy.get('#pages-input').should('have.value', '1-6,-2,-1')
  })

  it('updates the pages field when switching project', () => {
    // The real config has identical defaults for all projects, so stub the
    // project list to give each project a distinct pages value
    cy.intercept('GET', '/v0/projects', {
      projects: [
        { id: 'alpha', name: 'Alpha project', description: '', pages: '1-3' },
        { id: 'beta', name: 'Beta project', description: '', pages: '4-6,-2,-1' }
      ]
    })
    cy.visit('/')
    cy.get('#pages-input').should('have.value', '1-3')
    cy.get('select').select('Beta project')
    cy.get('#pages-input').should('have.value', '4-6,-2,-1')
  })

  it('sends the entered pages value with the extract request', () => {
    cy.intercept('POST', '/v0/projects/dummy/extract').as('extractRequest')
    // Select Dummy project
    cy.get('select').select('Dummy project')
    // Replace the prefilled default with a custom value
    cy.get('#pages-input').clear().type('1-3')
    // Upload pdf file and submit
    cy.get('input[type=file]').selectFile('cypress/fixtures/test-document.pdf', {force: true})
    cy.get('.btn-submit').click()
    // Check that the entered value is sent as a form field
    cy.wait('@extractRequest').then((interception) => {
      expect(multipartField(interception.request, 'pages')).to.eq('1-3')
    })
  })

  it('does not send a pages form field when the field is empty', () => {
    cy.intercept('POST', '/v0/projects/dummy/extract').as('extractRequest')
    // Select Dummy project and clear the prefilled default
    cy.get('select').select('Dummy project')
    cy.get('#pages-input').clear()
    // Upload pdf file and submit
    cy.get('input[type=file]').selectFile('cypress/fixtures/test-document.pdf', {force: true})
    cy.get('.btn-submit').click()
    // Check that no pages form field is sent
    cy.wait('@extractRequest').then((interception) => {
      expect(multipartField(interception.request, 'pages')).to.be.null
    })
  })

  it('shows file preview', () => {
    // Upload pdf file and check that dropzone and url input are no longer visible
    cy.get('input[type=file]').selectFile('cypress/fixtures/test-document.pdf', {force: true})
    cy.get('#dropzone').should('not.exist')
    cy.get('#fetch-from-url').should('not.exist')
    // Check that preview is visible
    cy.get('#file-preview').should('be.visible')
    cy.get('#url-preview').should('not.exist')
    cy.get('.btn-clear').should('have.length', 2)
  })

  it('uploads files with drag and drop', () => {
    // Check that file preview is not visible
    cy.get('#file-preview').should('not.exist')
    // Drop file on dropzone
    cy.get('#dropzone').selectFile('cypress/fixtures/test-document.pdf', { action: 'drag-drop' })
    // Check that preview is visible
    cy.get('#file-preview').should('be.visible')
    cy.get('#url-preview').should('not.exist')
  })

  it('fetches files from URL', () => {
    // Check that URL preview is not visible
    cy.get('#url-preview').should('not.exist')
    // Type in pdf url
    cy.get('#url-input').type('https://pdfobject.com/pdf/sample.pdf')
    // Click button to fetch pdf
    cy.get('#button-select-url').click()
    // Check that preview is visible
    cy.get('#url-preview').should('be.visible')
    // Check that URL is displayed
    cy.get('#url-preview a').invoke('text').should('contain', 'https://pdfobject.com/pdf/sample.pdf')
  })

  it('shows results after submit', () => {
    // Check that submit button is disabled
    cy.get('.btn-submit').should('have.class', 'disabled')
    // Select Dummy project
    cy.get('select').select('Dummy project')
    // Upload pdf file
    cy.get('input[type=file]').selectFile('cypress/fixtures/test-document.pdf', {force: true})
    // Check that results are not shown
    cy.get('#results p').should('be.visible')
    cy.get('#results table').should('not.exist')
    // Check that submit button is not disabled
    cy.get('.btn-submit').should('not.have.class', 'disabled')
    // Click submit button
    cy.get('.btn-submit').click()
    // Check that results are visible
    cy.get('#results p').should('not.exist')
    cy.get('#results table').should('be.visible')
    // Stub the clipboard: navigator.clipboard.readText() is flaky in
    // headless Electron (it can hang and stall the page, which surfaces
    // as a cy.screenshot() timeout). Asserting the writeText call
    // instead is deterministic.
    cy.window().then((win) => {
      cy.stub(win.navigator.clipboard, 'writeText').resolves()
    })
    // Check that copy buttons copy correct values
    cy.get('.btn-copy').eq(0).click()
    cy.window()
      .its('navigator.clipboard.writeText')
      .should('have.been.calledWith', 'en')
  })

  it('hides preview and results after clear', () => {
    // Select Dummy project
    cy.get('select').select('Dummy project')
    // Upload pdf file and submit
    cy.get('input[type=file]').selectFile('cypress/fixtures/test-document.pdf', {force: true})
    cy.get('.btn-submit').click()
    // Check that results are visible
    cy.get('#results p').should('not.exist')
    cy.get('#results table').should('be.visible')
    // Click clear button
    cy.get('.btn-clear').eq(0).click()
    // Check that results are not visible
    cy.get('#results p').should('be.visible')
    cy.get('#results table').should('not.exist')
    // Check that dropzone and preview is not
    cy.get('#dropzone').should('be.visible')
    cy.get('#fetch-from-url').should('be.visible')
    cy.get('#file-preview').should('not.exist')
    cy.get('#url-preview').should('not.exist')
    cy.get('.btn-clear').should('not.exist')
  })

  it('converts results to MARC and displays the fields', () => {
    // Select Dummy project, upload pdf and submit
    cy.get('select').select('Dummy project')
    cy.get('input[type=file]').selectFile('cypress/fixtures/test-document.pdf', {force: true})
    cy.get('.btn-submit').click()
    // Check that the raw data tab is shown first
    cy.get('#results table').should('be.visible')
    cy.get('#tab-marc tbody tr').should('have.length', 0)
    // Click the MARC tab to trigger conversion
    cy.get('#marc').click()
    // Check that a row is rendered for each MARC field
    cy.get('#tab-marc table').should('be.visible')
    cy.get('#tab-marc tbody tr').should('have.length', 9)
    // Check that tags and indicators are rendered correctly
    cy.get('#tab-marc tbody tr').eq(3).find('td').eq(0).invoke('text').should('contain', '24500')
    // Check that subfields are rendered correctly
    cy.get('#tab-marc .table-col-value').eq(0)
      .should('contain', '|a 978-0-123456-78-9 |q electronic resource')
    cy.get('#tab-marc .table-col-value').eq(1)
      .should('contain', '|a 10.1234/example.doi.12345')
    // Stub the clipboard: navigator.clipboard.readText() is flaky in
    // headless Electron (it can hang and stall the page, which surfaces
    // as a cy.screenshot() timeout). Asserting the writeText call
    // instead is deterministic.
    cy.window().then((win) => {
      cy.stub(win.navigator.clipboard, 'writeText').resolves()
    })
    // Check that the first MARC row is copied correctly
    cy.get('#tab-marc .btn-copy').eq(0).click()
    cy.window()
      .its('navigator.clipboard.writeText')
      .should('have.been.calledWith', '$$a978-0-123456-78-9$$qelectronic resource')
  })

  it('shows correct error messages', () => {
    // Upload non-pdf file
    cy.get('input[type=file]').selectFile('cypress/fixtures/test-document.txt', {force: true})
    // Check that file preview does not exist
    cy.get('#file-preview').should('not.exist')
    // Check that correct error message is displayed
    cy.get('.error-message').should('have.length', 1)
    cy.get('.error-message').eq(0).invoke('text').should('contain', 'This file format is not supported. Please select a PDF document.')

    // Intercept and block all POST requests
    cy.intercept({
    method: 'POST',
      url: '*'
    }, req => {
      req.destroy()
    })
    // Upload PDF file and submit it
    cy.get('input[type=file]').selectFile('cypress/fixtures/test-document.pdf', {force: true})
    cy.get('.btn-submit').click()
    // Check that correct error message is displayed
    cy.get('.error-message').should('have.length', 1)
    cy.get('.error-message').eq(0).invoke('text').should('contain', 'Metadata extraction failed.')
  })

  it('shows the MARC error message when conversion fails', () => {
    // Stub the conversion endpoint to return a 500 error, simulating a MARC service failure
    cy.intercept('POST', '/v0/convert', { statusCode: 500, body: { detail: 'MARC service is unavailable' } })
    /// Select Dummy project, upload pdf and submit
    cy.get('select').select('Dummy project')
    cy.get('input[type=file]').selectFile('cypress/fixtures/test-document.pdf', {force: true})
    cy.get('.btn-submit').click()
    // Switch to the MARC tab
    cy.get('#marc').click()
    // Assert the error message from the API response is displayed
    cy.get('#tab-marc .error-message').should('contain', 'MARC service is unavailable')
    // Assert no results table is rendered when conversion fails
    cy.get('#tab-marc table').should('not.exist')
  })
})
